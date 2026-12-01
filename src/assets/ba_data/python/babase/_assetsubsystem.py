# Released under the MIT License. See LICENSE for details.
#
"""The client-side asset-package subsystem (``app.assets``).

The runtime acquire/track/prune manager for downloadable asset packages
(initiative: asset-packages CAS migration, Phase 4). It consumes the
Tier-1 resolve message + Tier-2 ``/casblob`` transport (already built and
dev-validated) and turns it into the ``app.assets.resolve([apvernums])``
contract: given a set of asset-package-version ids, make every one of
them available to the C++ asset layer — pulling any missing CAS blobs
from the connected basn node and committing the resolved packages into
the runtime registry.

This module implements build-order step 2 of the consolidated design:
the subsystem skeleton, the ``resolve()`` loop, the shared atomic
CAS-writer, and the two-location diff. GC/prune (step 3), fallback
policy + ``allow_downloads`` semantics (step 4), and real dimension
selection (step 5) layer on top of this in later steps.
"""

# This is a cohesive single-class subsystem (writable-CAS management,
# resolve loop, fallback policy, and GC), so it legitimately runs long;
# we keep it as one primary module rather than fracturing the class.
# pylint: disable=too-many-lines

import os
import json
import time
import random
import asyncio
import tempfile
import functools
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Annotated, override

import _babase
from babase._appsubsystem import AppSubsystem
from babase._assetresolvetrace import (
    ResolveTrace,
    Tier1Attempt,
    BlobAttempt,
    LocalResolveTimes,
    describe_blob_attempts,
)
from babase._logging import assetmanagerlog as logger

from efro.error import (
    CommunicationError,
    is_urllib3_communication_error,
)
from efro.util import strip_exception_tracebacks
from efro.threadpool import queue_depth, live_thread_count, busy_workers
from efro.dataclassio import (
    ioprepped,
    IOAttrs,
    dataclass_from_dict,
    dataclass_to_json,
)
from bacommon.assetpackage import AssetPackageResolveError, ApverNum
from bacommon.cloud import (
    ResolveAssetPackageMessage,
    ResolveAssetPackageResponse,
)
from bacommon import assetcas

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from bacommon import securedata
    from bacommon.assetpackage import AssetPackageDisplayInfo
    from bacommon.cloud import AssetPackageBuildProgress, ResolvedFlavorManifest
    from bacommon.locale import Locale

    from babase import LangStr
    from bacommon.loctext import StringSelector
    from babase._accountv2 import AccountV2Handle

#: Accumulated resolve output: ``(register_specs, manifest_pkgs, fell_back)``
#: where ``register_specs`` is ``[(apvernum, coord, entries), ...]``,
#: ``manifest_pkgs`` is ``{apvernum: {coord: fm_hash}}`` and ``fell_back`` is
#: ``{apvernum: {desired_coord: fallback_coord}}`` — per package (an entry
#: for *every* resolved apvernum, empty when nothing fell back, so
#: consumers can see recoveries, not just degradations).
_ResolveAccum = tuple[
    list[tuple[ApverNum, str, dict[str, dict[str, str]]]],
    dict[ApverNum, dict[str, str]],
    dict[ApverNum, dict[str, str]],
]

#: Packages already warned about as pending deletion this run (string or
#: numeric id as text), so each is mentioned once.
_pending_deletion_warned: set[str] = set()


def _note_pending_deletion(
    apvernum: ApverNum, response: ResolveAssetPackageResponse
) -> None:
    """Warn once per run if a resolved package is pending deletion.

    Its owner has asked for it to be deleted; it keeps working until
    the given time. Logged on the user logger, which never arms a log
    report, so popular mods using such a package can't flood the server
    with reports; modders see it in their logs and the dev console.
    """
    from babase._logging import userlog

    when = response.pending_deletion_time
    if when is None:
        return
    label = response.resolved_apverid or str(apvernum)
    if label in _pending_deletion_warned:
        return
    _pending_deletion_warned.add(label)
    userlog.warning(
        'Asset package %s is scheduled for deletion by its owner on'
        ' %s UTC. Anything using it (such as a mod) will lose it then.',
        label,
        when.strftime('%Y-%m-%d %H:%M'),
    )


#: Max concurrent CAS-blob downloads, run on a dedicated thread pool (NOT the
#: shared app threadpool). Each in-flight download buffers its whole blob in
#: RAM, so peak download memory is roughly this times blob-size -- a real
#: constraint on low-end Android (scarce RAM + an aggressive low-memory killer).
#: Set to 8 from measured numbers: a warm-node sweep showed near-linear speedup
#: through 4 and a further ~20% at 8 (download throughput still climbing, not
#: yet bandwidth-saturated), so 8 meaningfully cuts time-to-first-menu while
#: staying under the urllib3 pool's per-host maxsize (10) so connections get
#: reused rather than churned. Overridable via BA_BLOB_DOWNLOAD_CONCURRENCY for
#: testing; if you raise it past 10, bump that maxsize in _env.py to match.
_BLOB_DOWNLOAD_CONCURRENCY = int(
    os.environ.get('BA_BLOB_DOWNLOAD_CONCURRENCY', '8')
)

#: Per-request timeout for individual CAS-blob downloads. The shared
#: urllib3 pool's default total timeout (10s) is sized for small API
#: calls; blob fetches can legitimately take longer when the node is
#: cold for a blob (cache miss -> upstream fetch before headers) or the
#: link is slow, so they get their own more generous budget. Still a
#: *total* cap so a wedged request can't hang a resolve indefinitely.
_BLOB_DOWNLOAD_TIMEOUT_SECONDS = 60.0

#: Attempts per individual CAS-blob download before failing the resolve.
#:
#: The shared urllib3 pool runs with ``retries=False`` on purpose (see
#: ``_env.py`` -- urllib3's retry machinery hides exceptions from us,
#: which breaks the strip_exception_tracebacks cycle discipline), so
#: without this a single transient stall on ONE blob fails an entire
#: bring-up. That matters because blobs are by far the most numerous
#: request a resolve makes -- dozens to hundreds across
#: ``_BLOB_DOWNLOAD_CONCURRENCY`` workers -- so they are where a blip is
#: overwhelmingly most likely to land. Observed 2026-08-07: one blob's
#: TLS handshake stalled and took construct-mode down with it.
#:
#: The manifest path already does this (``_tier1_manifests_with_retries``)
#: and this mirrors its shape. Kept deliberately small: with N workers a
#: genuine outage costs N x (timeout + backoff) before we give up, so
#: two attempts buys blip-immunity without dragging out real failures.
_BLOB_DOWNLOAD_MAX_ATTEMPTS = 2

#: Backoff before a retried blob download. Short -- the failures worth
#: retrying here are packet-level blips, not server recovery windows.
_BLOB_DOWNLOAD_RETRY_DELAY_SECONDS = 1.0


def _init_blob_download_thread() -> None:
    """Name dedicated blob-download threads for profiling clarity."""
    _babase.set_thread_name('ballistica asset-dl')


def _flatten_fell_back(
    fell_back_by_pkg: dict[ApverNum, dict[str, str]],
) -> dict[str, str]:
    """Merge per-package fell-back maps into the flat public form.

    The flat ``{desired_coord: chosen_coord}`` shape
    (:attr:`ResolveResult.fell_back`) loses per-package attribution but
    is what callers and log lines want for a quick "did anything
    degrade" readout.
    """
    out: dict[str, str] = {}
    for pkg_fell_back in fell_back_by_pkg.values():
        out.update(pkg_fell_back)
    return out


#: How long a download leg waits for the connected node to come up before
#: giving up. Downloads route through the node, which connects a beat
#: after boot, so a resolve kicked at boot (e.g. construct-mode) would
#: otherwise race the connection. Only waited when a download is actually
#: needed (fully-local/bundled resolves never reach this).
_NODE_WAIT_SECONDS = 20.0

#: How long an asset-package may go untouched before GC may evict it.
#: A package/flavor-manifest survives a GC pass if it was registered
#: this process lifetime (pinned) or its ``last_used`` is within this
#: window. Pure-reachability data blobs ignore this (they live iff some
#: surviving flavor-manifest references them).
_GC_CUTOFF_SECONDS = 30.0 * 24.0 * 3600.0  # 30 days.

#: Self-imposed GC wall-clock budget. Kept under the shutdown-task
#: cancel (12s) / suicide (15s) so a slow sweep exits cleanly and
#: resumes next run rather than tripping the shutdown timeout path.
_GC_BUDGET_SECONDS = 8.0

#: How long the GC pass waits to acquire the single-in-flight guard
#: before skipping (best-effort; at shutdown nothing competes).
_GC_BUSY_TIMEOUT_SECONDS = 2.0

#: Number of single-level CAS shard dirs (first 2 hex chars of a hash).
_CAS_SHARD_COUNT = 256

#: The canonical asset-package buckets, in registration order. A bucket is
#: a delivery-variation coordinate (everything that varies together in how
#: it's delivered), not an asset-kind namespace -- so e.g. cube maps ride
#: 'textures' (same profile/render_space/tier dimensions as 2D textures)
#: and collision meshes ride 'constant'. See the bucketing-model rules in
#: the asset-packages design doc.
_BUCKETS = (
    'constant',
    'language',
    'textures',
    'audio',
    'meshes',
)

#: Per-bucket fallback flavor coord (or None) — used ONLY for the
#: builtin/projectconfig bootstrap package, whose fallbacks are
#: guaranteed bundled. Every other package is exact-or-fail. Single
#: fallback per bucket for now; :meth:`AssetSubsystem._fallback_coord`
#: wraps this so a fallback *chain* is a non-breaking later change.
#: Texture tiers cheapest-first. The server may hand back a *lower* tier
#: than we asked for when the requested one isn't built yet, so we can
#: play now and pick up full quality on a later resolve. Only tier may
#: ever be substituted -- profile and render_space are capability axes
#: (what this device can actually decode), so a mismatch there is an
#: error, not a downgrade.
_TEXTURE_TIER_ORDER = ('preview', 'regular', 'ultra')

#: App-config key recording that the player is on reduced-quality assets.
#: Persisted (rather than kept in memory) so the all-clear can be shown
#: on a later run when that's where the upgrade lands. Only ever cleared
#: from :meth:`AssetSubsystem._report_flavor_quality` — i.e. on the heels
#: of an actual successful full-quality resolve, never from a mere
#: startup check.
_FALLBACK_ASSETS_CONFIG_KEY = 'ShowingFallbackAssets'

#: Backoff bounds for the background full-quality re-resolve loop that
#: runs while any resolved package is on fallback-quality flavors (see
#: :meth:`AssetSubsystem._quality_retry_loop`). The server enqueues the
#: requested tier's build the moment it serves a substitute, and those
#: builds typically land within minutes (sometimes seconds when only a
#: little was missing), so we start checking almost immediately —
#: no-progress retries are just a cheap Tier-1 round-trip — and double
#: our way out to a gentle steady-state poll.
_QUALITY_RETRY_MIN_SECONDS = 5.0
_QUALITY_RETRY_MAX_SECONDS = 900.0

#: Background acquisition of *wanted* packages (character-skins lazy
#: media): how long an apvernum stays wanted with nothing on screen
#: re-noting it, and the per-package cooldowns after failures --
#: transient ones (no node, communication trouble, server internal)
#: back off exponentially and reset when connectivity comes up; hard
#: ones (access denied, not found, bad content, client too old,
#: auth required) sit out for a long while, since re-asking is an
#: expensive way to get the same answer.
_WANTED_MAX_AGE_SECONDS = 30.0
_WANTED_TRANSIENT_MIN_SECONDS = 5.0
_WANTED_TRANSIENT_MAX_SECONDS = 120.0
_WANTED_HARD_FAIL_SECONDS = 3600.0
#: Failure codes that are not worth retrying soon.
_WANTED_HARD_FAIL_CODES = {
    AssetPackageResolveError.AUTH_REQUIRED,
    AssetPackageResolveError.ACCESS_DENIED,
    AssetPackageResolveError.NOT_FOUND,
    AssetPackageResolveError.INVALID,
    AssetPackageResolveError.CONTENT,
    AssetPackageResolveError.CLIENT_TOO_OLD,
}
# Hard failures that will never come right for this client (see
# _note_wanted_failure).
_WANTED_UNAVAILABLE_CODES = {
    AssetPackageResolveError.NOT_FOUND,
    AssetPackageResolveError.INVALID,
    AssetPackageResolveError.CONTENT,
    AssetPackageResolveError.CLIENT_TOO_OLD,
}
_BUCKET_FALLBACKS: dict[str, str | None] = {
    'constant': None,  # No flavor dimension; 'constant' is always present.
    'language': 'language/eng',
    # Serves cube maps too -- they share the textures bucket (decision #24).
    'textures': 'textures/fallback_v1.gamma.regular',
    # vorbis_v1 is audio's only real profile (decision #25), so desired
    # == fallback for GUI builds today; this entry matters only if a
    # non-bundled audio dimension (e.g. an ultra tier) appears later.
    'audio': 'audio/vorbis_v1.regular',
    # Same story for meshes (decision #26): bob_v1 is the only real
    # profile, so desired == fallback for GUI builds today.
    'meshes': 'meshes/bob_v1.regular',
}


class AssetResolveError(Exception):
    """A call to :meth:`AssetSubsystem.resolve` failed.

    The resolve is all-or-nothing: when this is raised nothing was
    committed to the native asset registry (some CAS blobs may have
    landed on disk as harmless garbage that a later resolve reuses or
    GC reclaims).
    """

    def __init__(
        self,
        message: str,
        code: AssetPackageResolveError | None = None,
        server_message: str | None = None,
        package: AssetPackageDisplayInfo | None = None,
    ) -> None:
        super().__init__(message)
        #: The package the failure is about, when the server named one
        #: (sign-in needed / access denied); else None. For saying which
        #: package in the client's own words ("asset package 'foo' by
        #: efro").
        self.package = package
        #: The server's structured reason, when the failure came from a
        #: Tier-1 resolve response; None for client-side / transport
        #: failures. Branch on this rather than parsing the message.
        self.code = code
        #: The server's raw human-readable error (without the client-added
        #: ``apvernum:`` prefix), when this came from a Tier-1 resolve
        #: response; else None. Lets callers surface the server's own
        #: wording (e.g. an access-denied message naming the account).
        self.server_message = server_message


class _BlobFetchError(AssetResolveError):
    """A CAS-blob download failed for good; carries how each try went."""

    def __init__(self, message: str, attempts: list[BlobAttempt]) -> None:
        super().__init__(message)
        self.attempts = attempts


class AssetAuthRequiredError(AssetResolveError):
    """Tier-1 resolve failed: a non-public version needs a signed-in account.

    Signing in with an account that has access (and retrying) may
    succeed. Raised when the server returns
    :attr:`~bacommon.assetpackage.AssetPackageResolveError.AUTH_REQUIRED`.
    """


class AssetAccessDeniedError(AssetResolveError):
    """Tier-1 resolve failed: the signed-in account lacks access.

    The account is authenticated but isn't the owner / on the package's
    dev team. Raised when the server returns
    :attr:`~bacommon.assetpackage.AssetPackageResolveError.ACCESS_DENIED`.
    """


class AssetClientTooOldError(AssetResolveError):
    """Tier-1 resolve refused: this app build is too old for current assets.

    The server's asset manifests use logical paths this build can't
    address; the user must update. Raised when the server returns
    :attr:`~bacommon.assetpackage.AssetPackageResolveError.CLIENT_TOO_OLD`.
    """


class AssetContentError(AssetResolveError):
    """Tier-1 resolve failed: the package's own source content is bad.

    The package failed to build due to a problem in its source assets
    (e.g. a malformed sound or texture file) — something the package
    author can fix. ``server_message`` names the offending source
    file(s), so surface it verbatim. Raised when the server returns
    :attr:`~bacommon.assetpackage.AssetPackageResolveError.CONTENT`.
    """


class AssetResolveAbortedError(AssetResolveError):
    """An asset-subsystem operation was abandoned because we're shutting down.

    Raised when off-thread work can no longer be dispatched because the
    app has begun shutting down (e.g. the threadpool was torn down out
    from under an in-flight resolve or GC). It is a benign, expected
    outcome -- not a real failure -- so callers should bow out quietly
    rather than logging it as an error.
    """


#: Which :class:`AssetResolveError` subclass a Tier-1 resolve raises for
#: each structured server code (codes without an entry get the base
#: class).
_RESOLVE_ERROR_TYPES: dict[
    AssetPackageResolveError, type[AssetResolveError]
] = {
    AssetPackageResolveError.AUTH_REQUIRED: AssetAuthRequiredError,
    AssetPackageResolveError.ACCESS_DENIED: AssetAccessDeniedError,
    AssetPackageResolveError.CLIENT_TOO_OLD: AssetClientTooOldError,
    AssetPackageResolveError.CONTENT: AssetContentError,
}


def _attempt_outcome(exc: AssetResolveError) -> str:
    """Short description of a failed Tier-1 attempt, for resolve traces.

    Separates the cases a diagnosis hinges on: our own hop never got
    through (a comm error -- no connection), versus the server answering
    with a failure code (``INTERNAL`` being the server-side trouble that
    retries exist for).
    """
    if isinstance(exc.__cause__, CommunicationError):
        return f'comm-error ({exc.__cause__})'
    if exc.code is not None:
        return f'server {exc.code.name}'
    return f'error ({exc})'


@dataclass
class _GcSweepStats:
    """Outcome of one GC sweep (internal)."""

    freed_files: int
    freed_bytes: int
    shards_done: int
    cut_off: bool
    next_shard: int
    sweep_secs: float


@dataclass
class _OneResult:
    """Per-apvernum resolve outcome (internal)."""

    #: Chosen ``coord -> flavor-manifest hash`` to register for this package.
    coords: dict[str, str]
    #: Chosen ``coord -> {logical_path: {part: data-hash}}`` registry
    #: entries (part-keyed component files per logical asset; decision
    #: #16). A null asset is an empty part map ``{}``.
    entries: dict[str, dict[str, dict[str, str]]]
    #: Buckets that fell back: ``desired_coord -> chosen_fallback_coord``.
    fell_back: dict[str, str]


@dataclass
class _LocalScan:
    """What one pass over local state has already read (internal).

    A pass asks the same questions several times over: every package
    wants the bundle and cache manifests, and a flavor is checked for
    completeness when scanning and again when chosen. Each answer is
    read once and kept here.

    Lives for one synchronous pass only. Never reuse one across a
    download: a flavor found incomplete stays that way in here.
    """

    #: The bundle manifest, once read.
    bundle: dict[ApverNum, dict[str, str]] | None = None
    #: The cache manifest, once loaded.
    manifest: _CacheManifest | None = None
    #: ``flavor-manifest hash -> registry entries``, or None for a
    #: flavor that isn't fully present.
    flavors: dict[str, dict[str, dict[str, str]] | None] = field(
        default_factory=dict
    )
    #: Data blobs checked for presence, and how long that took in all.
    blob_checks: int = 0
    blob_check_seconds: float = 0.0


@dataclass
class _PkgManifests:
    """One package's Tier-1 result, before its blobs are fetched (internal).

    The seam between the two halves of acquiring a package: what the
    server resolved (``coords``), what that implies we still need
    (``needed``), and the capability token to fetch it with. Splitting
    these lets every package's fetches share one pool.
    """

    apvernum: ApverNum
    #: Resolved ``coord -> flavor-manifest hash``.
    coords: dict[str, str]
    #: Every data blob the resolved flavor-manifests reference, as
    #: ``hash -> canonical size`` (including ones already on disk;
    #: :meth:`AssetSubsystem._fetch_blobs` filters).
    needed: dict[str, int]
    #: Short-lived ``/casblob`` capability token; ``None`` when the
    #: server returned none (fine when nothing needs fetching).
    token: securedata.Archive | None


@dataclass
class ResolveResult:
    """Outcome of a successful :meth:`AssetSubsystem.resolve`."""

    #: The apvernums that were resolved + committed.
    apvernums: list[ApverNum]

    #: Buckets that fell back to a different flavor than requested,
    #: as ``{desired_coord: chosen_coord}``, merged across the resolved
    #: packages.
    fell_back: dict[str, str] = field(default_factory=dict)

    #: Whether anything had to be fetched (as opposed to everything
    #: already being local).
    downloaded: bool = False

    #: Time spent queued behind other resolves before this one ran.
    queue_seconds: float = 0.0

    #: Whether the whole request was already in place from an earlier
    #: resolve this run, so no work was done at all.
    already_resolved: bool = False


class ResolvePhase(Enum):
    """Coarse phase of an in-flight resolve, for progress feedback."""

    #: Talking to the server to resolve the requested flavor(s).
    RESOLVING = 'resolving'
    #: The server is assembling/compiling the package (not emitted by the
    #: client today -- a slot for the server to report build status into;
    #: see :attr:`ResolveProgress.detail`).
    BUILDING = 'building'
    #: Fetching data blobs from the connected node.
    DOWNLOADING = 'downloading'


@dataclass
class ResolveProgress:
    """A snapshot of an in-flight resolve, for progress feedback.

    Handed to the ``on_progress`` callback of :meth:`AssetSubsystem.resolve`
    (on the logic thread) whenever progress advances. Counts are cumulative
    across the whole resolve; the totals grow as each package's manifest
    reveals its blobs, so ``done``/``total`` is a moving target rather than a
    value known up front -- fine for a status line and good enough for a
    simple progress bar.

    Intentionally minimal scaffolding; a richer model can extend it later.
    """

    #: What the resolve is doing right now.
    phase: ResolvePhase = ResolvePhase.RESOLVING

    #: The package currently being resolved/downloaded, if any.
    apvernum: ApverNum | None = None

    #: Optional human-readable status line. The allowance for the server to
    #: report what it's doing (e.g. ``'Compiling 5 assets…'``) during a
    #: resolve -- nothing populates it from the server yet (the Tier-1
    #: resolve is a single blocking request today), but consumers should
    #: prefer it over the phase when present so it lights up for free once
    #: the server-side reporting lands.
    detail: str | None = None

    #: Server-side build progress for the package currently building
    #: (the BUILDING phase): buckets built so far and the total for that
    #: one package. Per-package (the server builds one package at a time);
    #: ``None`` when not building or when the server hasn't reported counts
    #: yet (e.g. the initial 'preparing' sub-phase).
    build_units_done: int | None = None
    build_units_total: int | None = None

    #: True once *any* package has started building, even if the total
    #: step count isn't known yet (other packages still working out their
    #: own counts). Lets the display say "Building assets…" the moment
    #: work actually starts instead of sitting on "Preparing to build…"
    #: until the slowest package reports -- which reads as nothing
    #: happening while builds are in fact already running.
    build_started: bool = False

    #: Data blobs fetched so far, and the number known to need fetching.
    #: Unlike the build counts, these are a running total across ALL
    #: packages in the resolve (they only grow), so a single
    #: "N remaining" download readout spans the whole resolve.
    blobs_done: int = 0
    blobs_total: int = 0

    #: Bytes fetched so far, and the total of the blobs known to need
    #: fetching (from the manifests; the on-disk write may differ slightly).
    bytes_done: int = 0
    bytes_total: int = 0


#: Min seconds between throttled progress updates. The resolve emits one
#: event per blob / build-unit completed (see :meth:`_emit_progress`); this
#: caps how often those reach the dialog. Kept low (20/sec) so the meter
#: advances smoothly through a many-item resolve -- a ~500-blob download
#: otherwise batches into only a few visible jumps -- while still coalescing
#: a burst of fast-completing tiny blobs into at most one text-mesh rebuild
#: per tick. (Phase/package changes and the final caught-up frame bypass
#: the throttle entirely, so the bar still reaches 100%.)
_PROGRESS_UPDATE_INTERVAL = 0.05

#: Seconds between Tier-1 resolve polls while the server reports it's
#: still building the requested flavors.
_BUILD_POLL_INTERVAL_SECONDS = 1.0


def make_progress_reporter(
    on_update: Callable[[str | LangStr, float | None], None],
) -> Callable[[ResolveProgress], None]:
    """Build a throttled progress reporter.

    Pass the returned callable as ``on_progress`` to
    :meth:`AssetSubsystem.resolve`. It calls ``on_update(message, progress)``
    immediately on a phase or package change and then at most once per
    a short throttle interval (so a slow download keeps
    the user informed without spamming). ``progress`` is a ``0.0``–``1.0``
    fraction for a progress bar — ``0.0`` during phases with no known count
    (the bar is held at zero rather than hidden, so the display doesn't resize
    between phases). Messages are localized :class:`~babase.LangStr` values
    (builtin-package strings), except a server-provided
    :attr:`ResolveProgress.detail` which is shown verbatim as a raw string.
    """
    # The wrapper import is function-local by convention (modules
    # never import their own top-level package at module scope).
    from babase import _builtinassets

    strs = _builtinassets.strings.assets

    last_time = -1.0e9
    last_phase: ResolvePhase | None = None
    last_apvernum: ApverNum | None = None

    def report(progress: ResolveProgress) -> None:
        nonlocal last_time, last_phase, last_apvernum
        downloading = progress.phase is ResolvePhase.DOWNLOADING
        # Always let the "caught up" point through (e.g. the final X/X), even
        # under the throttle, so a quick download doesn't appear stuck at its
        # starting 0/X count.
        caught_up = (
            downloading and 0 < progress.blobs_total <= progress.blobs_done
        )
        now = _babase.apptime()
        # Update immediately on a phase change OR a package change (so a
        # per-package build line's package name updates promptly); else
        # throttle to avoid spamming a slow download.
        if (
            progress.phase is last_phase
            and progress.apvernum == last_apvernum
            and now - last_time < _PROGRESS_UPDATE_INTERVAL
            and not caught_up
        ):
            logger.debug(
                'progress: throttled update (phase=%s build=%s/%s'
                ' blobs=%d/%d apvernum=%s)',
                progress.phase.value,
                progress.build_units_done,
                progress.build_units_total,
                progress.blobs_done,
                progress.blobs_total,
                progress.apvernum,
            )
            return
        last_time = now
        last_phase = progress.phase
        last_apvernum = progress.apvernum

        # Build the message + bar fraction for this phase. A server-provided
        # detail is an escape hatch (unused by the standard flow) and wins if
        # present. The bar sits at 0.0 unless we have a real count.
        message: str | LangStr | None
        fraction = 0.0
        if progress.detail:
            message = progress.detail
        elif progress.phase is ResolvePhase.BUILDING:
            # One countdown spanning every package being built (they run
            # concurrently), so the bar advances steadily instead of
            # restarting per package.
            done = progress.build_units_done
            total = progress.build_units_total
            if done is not None and total is not None and total > 0:
                remaining = max(total - done, 0)
                message = strs.building_assets(count=remaining)
                fraction = done / total
            elif progress.build_started:
                # Building, but the total isn't final -- a package that
                # hasn't reported yet would make the count jump upward,
                # and a count that climbs is worse than no count. Say
                # what's true (building) and add the number once it can
                # be trusted, rather than holding an idle-sounding
                # message while work is already running.
                message = strs.building_assets_no_count
            else:
                # Nothing has started yet: the workspace compile and
                # leaf-build queue are still being worked out. A distinct
                # "Preparing to build…" verb so a stuck/looping prepare
                # reads as stuck rather than masquerading as progress.
                message = strs.preparing_build
        elif downloading and progress.blobs_total:
            # Single running total across the whole resolve (all packages).
            # The bar is weighted by BYTES, not blob count: sizes span
            # kilobyte icons to multi-megabyte atlases, so a count-based
            # bar lurches. The text stays a count -- 'N remaining' reads
            # more concretely than a byte figure.
            remaining = max(progress.blobs_total - progress.blobs_done, 0)
            message = strs.downloading_assets(count=remaining)
            fraction = (
                progress.bytes_done / progress.bytes_total
                if progress.bytes_total > 0
                else progress.blobs_done / progress.blobs_total
            )
        else:
            # RESOLVING with no detail: nothing to add (the display's own
            # title/initial state covers it).
            logger.debug(
                'progress: no message for update (phase=%s apvernum=%s)',
                progress.phase.value,
                progress.apvernum,
            )
            return
        # Diagnostic trace (DEBUG; available under ``ba.assetmanager=DEBUG``):
        # log every update with the structured fields behind it, so the exact
        # sequence and timing are reconstructable. (The message text itself is
        # logged at INFO by the on_update consumer -- the headless record.)
        logger.debug(
            'progress: update %r (phase=%s build=%s/%s'
            ' blobs=%d/%d bytes=%d/%d apvernum=%s)',
            message,
            progress.phase.value,
            progress.build_units_done,
            progress.build_units_total,
            progress.blobs_done,
            progress.blobs_total,
            progress.bytes_done,
            progress.bytes_total,
            progress.apvernum,
        )
        on_update(message, fraction)

    return report


@ioprepped
@dataclass
class _CachedPackage:
    """One downloaded asset-package-version's entry in the cache manifest."""

    #: ``bucket/flavor`` coord -> flavor-manifest blob hash. Mirrors the
    #: bundled manifest's per-package ``flavor_manifests`` shape so the
    #: cache stores flavor-manifests as hash-referenced CAS blobs exactly
    #: like the bundle.
    flavor_manifests: Annotated[dict[str, str], IOAttrs('fm')]

    #: Cache-only: wall-clock seconds of the last successful resolve that
    #: touched this package (consumed by GC in step 3; the bundle loader
    #: has no such field).
    last_used: Annotated[float, IOAttrs('lu')]


#: Layout epoch of the flavor-manifest blobs the cache manifest
#: references. Bumped when the server-side manifest shape changes
#: incompatibly, so a client upgrading across the change discards its
#: cached (old-shape) flavor manifests wholesale instead of serving
#: them to lookups that expect the new shape. Discard is cheap: leaf
#: data blobs are shape-invariant and stay reusable by hash, so a
#: re-resolve only re-downloads the small flavor-manifest blobs (the
#: orphaned old ones get swept by GC). History: 1 = original shape
#: (container-extension keys + single-char parts); 2 = pure
#: logical-path keys + ``<role>.<format>`` parts (asset-packages
#: decision #35, 2026-07-19); 3 = same shape as 2 — bumped purely to
#: flush caches poisoned during the #35 rollout window, when servers
#: could still hand a new client old-shape manifests that were then
#: committed under epoch 2 (see the ingestion-time shape validation
#: in ``_tier1_manifests``, which prevents that class going forward);
#: 4 = packages keyed by numeric id rather than string id (numeric
#: asset-package ids, 2026-09-30).
_CACHE_MANIFEST_LAYOUT_VERSION = 4


@ioprepped
@dataclass
class _CacheManifest:
    """App-maintained top-level manifest for the writable CAS cache.

    Lives at ``<cache_dir>/manifest.json``. References downloaded
    flavor-manifest blobs by hash (same blob layout as the bundle) plus
    cache-only timestamp tables for GC.
    """

    #: Numeric id -> cached package entry.
    packages: Annotated[dict[ApverNum, _CachedPackage], IOAttrs('p')] = field(
        default_factory=dict
    )

    #: Cache-only: flavor-manifest blob hash -> last-used wall-clock
    #: seconds. Keyed by hash (a hash is shared across coords/apvernums) so
    #: GC has one timestamp per flavor-manifest blob. Consumed in step 3.
    flavor_manifest_last_used: Annotated[dict[str, float], IOAttrs('f')] = (
        field(default_factory=dict)
    )

    #: The ``_CACHE_MANIFEST_LAYOUT_VERSION`` this manifest was written
    #: at. Defaults to 1 (not the current version!) so manifests
    #: predating the field read as the original epoch; construction
    #: sites must pass the current version explicitly. A mismatch on
    #: load discards the manifest (see ``_load_manifest``).
    layout_version: Annotated[int, IOAttrs('v')] = 1


class _ResolveGate:
    """Serial admission gate for asset resolves, with two priority classes.

    Exactly one holder runs at a time (like an ``asyncio.Lock``), but
    waiters are admitted by priority: a *foreground* (interactive,
    dialog-backed) resolve jumps ahead of any queued *background*
    (decorative/prefetch) resolves. This replaces the old
    wait-a-grace-then-raise single lock -- contended resolves now QUEUE
    rather than failing, and foreground work is never stuck behind
    background work.

    Non-preemptive: a background resolve already running is not
    interrupted; foreground work waits for it to finish, then goes next.
    In practice the only slow resolve (a real package download) is itself
    foreground, so background work waits on it, not the reverse.
    """

    def __init__(self) -> None:
        self._cond = asyncio.Condition()
        self._busy = False
        self._fg_waiting = 0

    async def acquire(self, *, background: bool) -> None:
        """Wait for exclusive access. Foreground waiters are served first."""
        async with self._cond:
            if background:
                # Yield to any current holder AND any waiting foreground.
                await self._cond.wait_for(
                    lambda: not self._busy and self._fg_waiting == 0
                )
            else:
                # Announce our foreground intent so background waiters hold
                # off, then wait only for the current holder to finish.
                self._fg_waiting += 1
                try:
                    await self._cond.wait_for(lambda: not self._busy)
                finally:
                    self._fg_waiting -= 1
            self._busy = True

    async def release(self) -> None:
        """Release exclusive access; wake all waiters to re-contend."""
        async with self._cond:
            assert self._busy
            self._busy = False
            self._cond.notify_all()


class AssetSubsystem(AppSubsystem):
    """Subsystem for acquiring + tracking downloadable asset packages.

    Accessed as ``babase.app.assets``. The public entry point is the
    async :meth:`resolve`; see the module docstring for scope.
    """

    @override
    def reset(self) -> None:
        # Restore the base asset set to its neutral placeholders (see
        # babase.set_base_asset_set). We run at every app-mode switch,
        # so this is what guarantees an incoming mode can never inherit
        # the outgoing one's art; restored rather than cleared since
        # base draws between modes too.
        _babase.restore_base_asset_placeholders_native()

    def __init__(self) -> None:
        super().__init__()

        # Priority-ordered serial admission gate covering resolve and GC.
        # One resolve at a time; foreground resolves jump ahead of queued
        # background ones. Its asyncio.Condition binds to the logic-thread
        # loop on first use.
        self._gate = _ResolveGate()

        # Where each resolve's time goes (see _assetresolvetrace): the one
        # admitted through the gate, plus those still queued at it.
        # Logic-thread writes; describe_activity() reads from anywhere.
        self._active_trace: ResolveTrace | None = None
        self._queued_traces: list[ResolveTrace] = []

        # Background acquirer for wanted packages (see _wanted_loop):
        # per-apvernum earliest next attempt (monotonic), the transient
        # backoff each is on, and the wake-up the native hook and
        # connectivity changes poke.
        self._wanted_task_active = False
        self._wanted_next_try: dict[ApverNum, float] = {}
        self._wanted_backoff: dict[ApverNum, float] = {}
        self._wanted_wake: asyncio.Event | None = None
        self._wanted_connectivity_reg: object | None = None

        # Pinned set: the monotonic union of every apvernum + flavor-manifest
        # hash committed into the native registry this process lifetime.
        # Never un-pinned until exit, so once we've told the engine an asset
        # is available GC/cap can never retract it (kills the un-pin-race
        # bug class). Reachable data blobs are pinned transitively (a pinned
        # flavor-manifest is present on disk, so GC's mark enumerates its
        # data blobs). Reset each process; not persisted.
        self._pinned_apvernums: set[ApverNum] = set()
        self._pinned_fm_hashes: set[str] = set()

        # Packages an async resolve has committed this run at exactly
        # the flavors asked for, with the desired coords they were
        # committed at. Asking for one again at the same coords is a
        # no-op (see _already_resolved); anything else -- a new locale,
        # a package that fell back to a lesser flavor -- takes the full
        # path, which updates or drops the entry. Logic-thread only.
        self._settled_coords: dict[ApverNum, dict[str, str]] = {}

        # Progress for the in-flight resolve. Single-in-flight (see
        # _gate), so one running snapshot is enough; the callback is set
        # per-resolve by resolve(on_progress=...).
        self._progress = ResolveProgress()
        self._progress_cb: Callable[[ResolveProgress], None] | None = None
        # Phase-transition trace (_emit_progress): when the current
        # resolve began, and the last phase we logged a transition for.
        self._progress_t_start = 0.0
        self._progress_phase_logged: ResolvePhase | None = None
        # Last server build-phase we logged, so identical re-polls of a
        # still-running build don't each get an INFO line.
        self._progress_build_phase: str | None = None
        # Packages whose server-side build we're still waiting on, and the
        # (done, total) units each has reported. Aggregated into one
        # countdown; the download readout is held back until this empties
        # (see _emit_progress).
        self._build_pending: set[ApverNum] = set()
        self._build_units: dict[ApverNum, tuple[int, int]] = {}
        # Packages not yet finished *acquiring* -- manifest resolved AND
        # blob totals registered. The phase flip waits on this rather than
        # on _build_pending, so the first download frame already knows the
        # full byte total instead of briefly reading '0 remaining'.
        self._acquire_pending: set[ApverNum] = set()
        # Data-blob hashes already claimed by some package's fetch, so two
        # packages referencing the same blob don't both download it.
        self._fetch_claimed: set[str] = set()

        # Texture tier is hard-coded for now; language is wired from the
        # real locale at resolve time; texture profile comes from the
        # _texture_profile property (headless-aware).
        self._texture_tier = 'regular'

        # Audio tier is likewise hard-coded for now (decision #25; no
        # preview tier — vorbis encodes are too cheap to need one). The
        # audio profile comes from the _audio_profile property
        # (headless-aware).
        self._audio_tier = 'regular'

        # Mesh tier is likewise hard-coded for now (decision #26;
        # REGULAR is the only tier — the dimension exists for a future
        # subdiv ULTRA). The mesh profile comes from the _mesh_profile
        # property (headless-aware).
        self._mesh_tier = 'regular'

        # Render-space (compositing space) flavor dimension (decision
        # #23). Hard-coded to 'gamma' — the only space the renderer
        # composites in today. Becomes runtime-toggleable when the
        # linear renderer lands; for now every client requests gamma.
        self._render_space = 'gamma'

        # Debug/repair affordance: when bundle reuse is disabled, the diff
        # ignores the bundle root so even bundled blobs are (re)downloaded
        # into the writable cache — lets the download+write leg be
        # exercised against an otherwise-fully-bundled package. Set via
        # BA_ASSET_NO_BUNDLE_REUSE=1 (test_game_run --asset-no-bundle-reuse).
        # Only takes effect for resolves that can download (see
        # _bundle_hidden below).
        self._reuse_bundle = os.environ.get('BA_ASSET_NO_BUNDLE_REUSE') != '1'

        # End-to-end asset-pipeline test seed (BA_ASSET_TEST_SEED;
        # test_game_run --asset-test-seed). Sent verbatim on every Tier-1
        # resolve: a non-empty value asks the server to rebuild the
        # package's whole build graph from scratch rather than serving
        # cache, so a launch can be timed against a genuinely cold
        # pipeline. Restricted server-side to one operator account (a
        # seeded resolve from anyone else is refused, not ignored).
        # Read once at construction -- it's a per-run choice.
        self._testseed = os.environ.get('BA_ASSET_TEST_SEED', '')

        # Whether bundle-hiding is active right now. Only ever true
        # during a resolve that is *allowed to download*: hiding the
        # bundle from a resolve that cannot download (the bootstrap
        # resolve_local, which has no network) doesn't exercise
        # anything, it just makes the builtin package unresolvable and
        # fatals the app. See _present.
        self._bundle_hidden = False

        # Which resolved packages are currently registered on fallback-
        # quality flavors, as {apvernum: {desired_coord: chosen_coord}}.
        # Updated by every successful downloads-allowed resolve (entries
        # appear when a package falls back and clear when a later resolve
        # of that package comes back all-ideal), so the union is an
        # honest "is anything in use degraded right now" signal spanning
        # every package resolved this session -- not just whichever set
        # the latest resolve happened to cover. Session-local; the
        # persistent half is the bool app-config flag.
        self._fallback_apvernums: dict[ApverNum, dict[str, str]] = {}

        # Whether the background full-quality retry task is alive (see
        # _ensure_quality_retry_task). Logic-thread only.
        self._quality_retry_active = False

        # Dedicated, deliberately-small pool for CAS-blob downloads, kept
        # separate from the shared app threadpool so a big download burst can't
        # starve other background work (and vice versa). Bounded at
        # _BLOB_DOWNLOAD_CONCURRENCY -- see that constant for why low.
        #
        # Created on demand per resolve (see _download_executor) and torn down
        # in resolve()'s finally, so its worker threads exist ONLY while a
        # download batch is actually in flight -- nothing lingers idle between
        # our infrequent, bursty downloads (construct-mode boot + occasional
        # acquisition). Keeps the steady-state footprint minimal on the
        # low-end-Android target this pool is tuned for, and sidesteps the
        # leftover-threads-at-shutdown problem entirely (no app-lifetime pool
        # to spin down -- which matters on mobile, where clean shutdowns are
        # rare and a hook might not fire). The re-spawn cost per download batch
        # is negligible next to the network IO it wraps.
        self._download_pool: ThreadPoolExecutor | None = None

    @override
    def on_app_running(self) -> None:
        # Register the GC pass as a shutdown task. It runs concurrently
        # with the rest of shutdown (the threadpool is still alive then;
        # it's torn down later in the atexit phase, so atexit is the wrong
        # home). v1 trigger is shutdown-only; a future on_app_suspend()
        # trigger will matter on mobile where clean shutdowns are rare.
        _babase.app.add_shutdown_task(self._run_gc())

    def _download_executor(self) -> ThreadPoolExecutor:
        """Return the CAS-blob download pool, creating it on first use.

        Lazily spun up the first time a resolve needs to download, and
        torn down in resolve()'s finally (see __init__ for the rationale),
        so worker threads exist only while a batch is in flight. Resolves
        are single-in-flight, so there's no concurrency on this attribute.
        """
        if self._download_pool is None:
            logger.info(
                'Creating blob-download pool (%d workers).',
                _BLOB_DOWNLOAD_CONCURRENCY,
            )
            self._download_pool = ThreadPoolExecutor(
                max_workers=_BLOB_DOWNLOAD_CONCURRENCY,
                thread_name_prefix='baassetdl',
                initializer=_init_blob_download_thread,
            )
        return self._download_pool

    # ---------------------------------------------------------------------
    # Paths.

    @property
    def _writable_assets_root(self) -> str:
        """Writable CAS root where downloaded blobs land."""
        return os.path.join(_babase.app.env.cache_directory, 'assets')

    def _bundled_blob_size(self, filehash: str) -> int | None:
        """Size of a blob in the bundle (shipped assets), or None.

        Backed natively so it works however the platform serves its
        bundle - plain files on most platforms, spans out of the apk
        archive on Android. Never probe bundle paths on disk directly.
        """
        return _babase.bundled_cas_blob_size(filehash)

    @property
    def _manifest_path(self) -> str:
        """The app-maintained top-level cache manifest path."""
        return os.path.join(_babase.app.env.cache_directory, 'manifest.json')

    @property
    def _gc_cursor_path(self) -> str:
        """Persisted rotating GC shard cursor path."""
        return os.path.join(_babase.app.env.cache_directory, 'gc_resume_shard')

    def _writable_blob_path(self, filehash: str) -> str:
        """Path a CAS blob would occupy in the writable root."""
        return assetcas.cas_blob_path(self._writable_assets_root, filehash)

    def _blob_exists(self, filehash: str, *, hide_bundle: bool = False) -> bool:
        """Is a CAS blob present (writable cache, then bundle)?

        Existence probe used by GC's mark phase and resolve scans.
        Unlike :meth:`_present` this needs no expected size.

        ``hide_bundle`` opts a caller into the debug bundle-hiding mode
        (see :meth:`_present`); it defaults off so GC always sees the
        real truth. GC deletes files, and a GC that believed bundled
        blobs were missing would drop live refs.
        """
        if os.path.isfile(self._writable_blob_path(filehash)):
            return True
        if hide_bundle and self._bundle_hidden:
            return False
        return self._bundled_blob_size(filehash) is not None

    def _read_blob(
        self, filehash: str, *, hide_bundle: bool = False
    ) -> bytes | None:
        """Contents of a CAS blob (writable cache, then bundle), or None.

        The bundle half is served natively (bundled blobs may live
        inside an archive such as the apk); see :meth:`_blob_exists`
        for the ``hide_bundle`` semantics.
        """
        path = self._writable_blob_path(filehash)
        if os.path.isfile(path):
            with open(path, 'rb') as infile:
                return infile.read()
        if hide_bundle and self._bundle_hidden:
            return None
        return _babase.bundled_cas_blob_bytes(filehash)

    # ---------------------------------------------------------------------
    # Dimensions, bucket coords, fallback policy.

    def resolve_flavor(self) -> tuple[str, str, str]:
        """The flavor we resolve asset packages with, as resolves send it.

        ``(texture_profile, texture_tier, language)``: what a resolve
        made right now would ask for. For telling the server ahead of
        time (it can then have that flavor of a package built before
        we go and ask for it). Logic thread.

        :meta private:
        """
        assert _babase.in_logic_thread()
        return (
            self._texture_profile,
            self._texture_tier,
            _babase.app.locale.current_locale.value,
        )

    @property
    def _texture_profile(self) -> str:
        """The active texture profile for resolves.

        Sourced from native :func:`_babase.preferred_texture_profile`,
        which owns texture-format/preference policy: ``null`` in headless
        and otherwise ``fallback_v1`` for now (real GPU-caps selection
        activates there in step 6 with native-format bundles + KTX2
        BC/ASTC decode).
        """
        return _babase.preferred_texture_profile()

    @property
    def _audio_profile(self) -> str:
        """The active audio profile for resolves (decision #25).

        Rides the texture profile's NULL-ness: headless builds (null
        textures) want no audio bytes either; everything else gets
        ``vorbis_v1``, the only real audio profile today. Mirrors the
        server-side derivation in ``standard_bucket_requests()``.
        """
        return 'null' if self._texture_profile == 'null' else 'vorbis_v1'

    @property
    def _mesh_profile(self) -> str:
        """The active display-mesh profile for resolves (decision #26).

        Rides the texture profile's NULL-ness exactly like audio:
        headless builds never load display-mesh bytes (collision
        meshes ride the constant bucket instead). Mirrors the
        server-side derivation in ``standard_bucket_requests()``.
        """
        return 'null' if self._texture_profile == 'null' else 'bob_v1'

    def _desired_coords(self, language: Locale) -> dict[str, str]:
        """The desired ``bucket -> coord`` for the active dimensions.

        Coords must be formed exactly as the build pipeline stores them in
        the manifests: ``constant``, ``language/<locale>``,
        ``textures/<profile>.<render_space>.<quality>``. The textures
        coordinate is ``.``-delimited (decision #23): ``/`` separates the
        asset-type from the flavor and ``.`` separates flavor dimensions,
        so neither may appear inside a value (``_`` is free, keeping
        ``desktop_v1``). Kept strictly one-way (built, never parsed).
        """
        return {
            'constant': 'constant',
            'language': self._language_coord(language),
            # Cube maps share this bucket -- same profile/render_space/tier
            # dimensions as 2D textures (decision #24).
            'textures': (
                f'textures/{self._texture_profile}'
                f'.{self._render_space}'
                f'.{self._texture_tier}'
            ),
            # Audio has its own profile/tier dimensions (decision #25).
            'audio': f'audio/{self._audio_profile}.{self._audio_tier}',
            # Display meshes likewise (decision #26); collision meshes
            # need no entry — they ride 'constant'.
            'meshes': f'meshes/{self._mesh_profile}.{self._mesh_tier}',
        }

    @staticmethod
    def _language_coord(language: Locale) -> str:
        """The ``language`` bucket's coord for a locale."""
        return f'language/{language.value}'

    def _flavor_candidates(self, bucket: str, desired_coord: str) -> list[str]:
        """Coords acceptable for ``bucket`` this run, best first.

        Just the desired coord for everything except textures, which may
        also be satisfied by a *cheaper tier* of the same profile and
        render_space — the server serves one when the requested tier is
        still building. Only tiers at or below the request are offered:
        a client asking for `preview` (the dev fast-iteration flavor)
        must not silently get something more expensive.

        Candidates are *constructed*, never parsed out of what came back
        — coords are strictly one-way (see :meth:`_desired_coords`) — so
        anything the server returns that we did not ask for simply is
        not among these and cannot be used.
        """
        if bucket != 'textures':
            return [desired_coord]
        try:
            idx = _TEXTURE_TIER_ORDER.index(self._texture_tier)
        except ValueError:
            return [desired_coord]
        return [
            f'textures/{self._texture_profile}.{self._render_space}.{tier}'
            for tier in reversed(_TEXTURE_TIER_ORDER[: idx + 1])
        ]

    def _acceptable_coords(self, language: Locale) -> set[str]:
        """Every coord a resolve is allowed to hand us, for validation.

        A served coord outside this set means the server substituted on a
        *capability* axis (profile / render_space) or used a coord
        vocabulary this build doesn't know — a bug, not a degradation,
        and potentially unrenderable. See :meth:`_validate_served_coords`.
        """
        desired = self._desired_coords(language)
        out: set[str] = set()
        for bucket, coord in desired.items():
            out.update(self._flavor_candidates(bucket, coord))
        return out

    def _validate_served_coords(
        self, apvernum: ApverNum, served: Iterable[str], language: Locale
    ) -> None:
        """Fail loudly if a resolve served a coord we can't accept.

        Tier substitution is expected and fine. A profile/render_space
        substitution is not: those encode what the device can decode, so
        registering one would be wrong rather than merely lower quality.
        Raising keeps the documented all-or-nothing contract of
        :class:`AssetResolveError` — nothing is committed — and makes a
        server-side mistake loud instead of leaving players quietly on
        the wrong assets with nothing in the logs to explain it.
        """
        acceptable = self._acceptable_coords(language)
        bad = [coord for coord in served if coord not in acceptable]
        if bad:
            logger.error(
                'Resolve for %s served unusable coord(s) %s;'
                ' acceptable were %s. This is a server-side bug --'
                ' only texture tier may ever be substituted.',
                apvernum,
                sorted(bad),
                sorted(acceptable),
            )
            raise AssetResolveError(
                f'{apvernum}: server returned unusable asset flavor(s):'
                f' {sorted(bad)}.'
            )

    @staticmethod
    def _fallback_coord(bucket: str) -> str | None:
        """The fallback flavor coord for a bucket (builtin package only)."""
        return _BUCKET_FALLBACKS.get(bucket)

    @staticmethod
    def _is_builtin(apvernum: ApverNum) -> bool:
        """Is this the builtin/bootstrap package (fallback-eligible)?

        Fallback applies only to bundled packages — their fallback flavors
        are guaranteed present on disk. Every other (download-only) package
        is exact-or-fail.
        """
        # pylint: disable=cyclic-import
        # Builtin-only set on purpose: a runtime-resolved non-builtin
        # package is also "loaded" (its strings merge) but is NOT
        # fallback-eligible -- it has no bundled flavor on disk.
        from babase._asset_packages import builtin_asset_package_apvernums

        return apvernum in builtin_asset_package_apvernums()

    # ---------------------------------------------------------------------
    # Public API.

    async def resolve(
        self,
        apvernums: list[ApverNum],
        *,
        allow_downloads: bool = True,
        on_download_starting: Callable[[], None] | None = None,
        on_progress: Callable[[ResolveProgress], None] | None = None,
        language: Locale | None = None,
        background: bool = False,
        label: str | None = None,
    ) -> ResolveResult:
        """Make every requested asset-package-version available natively.

        For each apvernum, each bucket resolves to its *desired* flavor
        (from the active dimensions) if that flavor's blobs are present
        locally (writable cache ∪ bundle); else, when ``allow_downloads``
        is set, the desired flavor is fetched from the connected node (one
        Tier-1 resolve + parallel Tier-2 blob fetches); else, for the
        builtin/bootstrap package only, the bucket's bundled fallback
        flavor is used; otherwise the resolve fails. Only if *every*
        requested apvernum fully succeeds are they committed into the C++
        registry in a single atomic swap and the cache manifest persisted;
        any failure raises :class:`AssetResolveError` and leaves the native
        registry untouched (all-or-nothing).

        When everything is already local (the warm path) the whole resolve
        runs in a single off-thread pass with no network and no per-package
        round-trips. ``on_download_starting`` (if given) is called once,
        on the logic thread, only when a real download is about to begin —
        letting callers surface download UI without a separate pre-scan.

        With ``allow_downloads=False`` the resolve is **offline** — entirely
        from local manifests, no Tier-1, no network, no plus subsystem
        needed.

        Must be awaited on the logic thread (kick from non-async code via
        :meth:`babase.App.create_async_task`). Blocking legs (the cloud
        resolve, ``/casblob`` fetches, file IO) are dispatched to
        :attr:`babase.App.threadpool`.

        Resolves are serialized (one at a time). ``background=True`` marks
        a decorative/prefetch resolve that queues behind -- and never
        blocks -- foreground (interactive) resolves; foreground is the
        default and matches all interactive/dialog-backed callers.

        ``label`` names the caller (``'doc-ui page'``, ``'locale switch
        -> deu'``, ...) in diagnostics: a slow or troubled resolve logs a
        summary of where its time went, and :meth:`describe_activity`
        names whatever is holding the queue.
        """
        assert _babase.in_logic_thread()

        # Everything asked for is already in place from an earlier
        # resolve this run: nothing to scan, register or write, and no
        # reason to wait behind whatever holds the queue.
        if self._already_resolved(apvernums, language):
            logger.debug(
                'resolve: %d package(s) already resolved; skipping: %s.',
                len(apvernums),
                apvernums,
            )
            return ResolveResult(
                apvernums=list(apvernums), already_resolved=True
            )

        # Priority-ordered serial admission: exactly one resolve runs at a
        # time, but foreground (interactive, dialog-backed) resolves jump
        # ahead of queued background (decorative/prefetch) ones. Contended
        # resolves QUEUE here rather than failing.
        logger.debug(
            'resolve: requested %d package(s) (background=%s): %s.',
            len(apvernums),
            background,
            apvernums,
        )
        trace = ResolveTrace(
            label=label or '(unlabeled)',
            apvernums=list(apvernums),
            background=background,
        )
        self._queued_traces.append(trace)
        try:
            await self._gate.acquire(background=background)
        except BaseException:
            # (Cancelled while queued: the caller gave up waiting.)
            self._queued_traces.remove(trace)
            trace.finished('cancelled while queued')
            self._log_trace_summary(trace)
            raise
        self._queued_traces.remove(trace)
        trace.admitted()
        trace.network_available_start, trace.transport_connected_start = (
            self._net_state()
        )
        self._active_trace = trace
        logger.debug(
            'resolve: admitted (background=%s) after %.3fs wait for %s.',
            background,
            trace.queue_seconds,
            apvernums,
        )
        outcome = 'ok'

        self._progress = ResolveProgress()
        self._progress_cb = on_progress
        # Phase-transition trace state (see _emit_progress). Reset per
        # resolve so each one's timeline starts at zero.
        self._progress_t_start = _babase.apptime()
        self._progress_phase_logged = None
        self._progress_build_phase = None
        # Bundle-hiding (BA_ASSET_NO_BUNDLE_REUSE) applies only to a
        # resolve that can actually download what it then considers
        # missing. Scoped to the resolve so the bootstrap local resolve
        # and the GC sweep always see the real bundle.
        self._bundle_hidden = not self._reuse_bundle and allow_downloads
        try:
            result = await self._resolve(
                apvernums, allow_downloads, on_download_starting, language
            )
            result.queue_seconds = trace.queue_seconds
            return result
        except Exception as exc:
            outcome = f'failed ({type(exc).__name__}: {exc})'
            # TLS cert-verify failures against our own nodes are
            # generally either a wrong system clock or something
            # *between* us and the node (TLS-intercepting antivirus/
            # proxy/DPI) — log context that lets a pasted user log
            # distinguish those before the error continues upward.
            await self._maybe_log_tls_diagnostics(exc)
            raise
        except BaseException:
            outcome = 'cancelled'
            raise
        finally:
            trace.fetch_bytes = self._progress.bytes_done
            trace.network_available_end, trace.transport_connected_end = (
                self._net_state()
            )
            trace.finished(outcome)
            self._active_trace = None
            self._log_trace_summary(trace)
            # Tear down the per-resolve download pool (if this resolve
            # created one) so its worker threads don't outlive the batch.
            # cancel_futures drops any unstarted fetches; idle workers (the
            # state once the fetch gather has drained) exit immediately.
            # Done before releasing the gate so the pool is fully gone
            # before any next resolve could spin up a fresh one.
            if self._download_pool is not None:
                self._download_pool.shutdown(wait=True, cancel_futures=True)
                self._download_pool = None
            self._progress_cb = None
            self._bundle_hidden = False
            await self._gate.release()
            logger.debug('resolve: released (background=%s).', background)

    def _already_resolved(
        self, apvernums: list[ApverNum], language: Locale | None
    ) -> bool:
        """Is every one of these in place at exactly what's being asked for?

        True only for packages a resolve committed this run at their
        desired flavors in the requested locale. Committed packages are
        pinned (never retracted or collected while we run), so a repeat
        resolve could only re-register the same buckets, rebuild the
        same string table and rewrite the same manifest.

        Packages on a fallback flavor never count: resolving those again
        is how the better flavor gets picked up.
        """
        # Bundle-hiding exists to force real downloads; stay out of its way.
        if not self._reuse_bundle:
            return False
        if language is None:
            language = _babase.app.locale.current_locale
        desired = self._desired_coords(language)
        return all(
            self._settled_coords.get(apvernum) == desired
            and apvernum not in self._fallback_apvernums
            for apvernum in apvernums
        )

    def describe_activity(self) -> str:
        """Describe what the resolve queue is doing right now.

        For diagnostics -- e.g. a caller that timed out waiting on a
        resolve can say what it was stuck behind. Safe to call from any
        thread (a best-effort snapshot).
        """
        active = self._active_trace
        queued = list(self._queued_traces)
        avail, connected = self._net_state()
        parts = [
            (
                f'running: {active.describe_now()}'
                if active is not None
                else 'running: nothing'
            ),
            f'queued: {len(queued)}'
            + (
                ' (' + '; '.join(t.describe_now() for t in queued) + ')'
                if queued
                else ''
            ),
            f'network available={avail}, transport connected={connected}',
        ]
        return '; '.join(parts) + '.'

    @staticmethod
    def _net_state() -> tuple[bool | None, bool | None]:
        """(OS network available, cloud transport connected), if known."""
        app = _babase.app
        try:
            avail: bool | None = app.net.available
        except Exception:
            avail = None
        plus = app.plus
        try:
            connected = None if plus is None else plus.cloud.is_connected()
        except Exception:
            connected = None
        return avail, connected

    @staticmethod
    def _log_trace_summary(trace: ResolveTrace) -> None:
        """Log a slow/troubled resolve's account of where time went."""
        level = trace.summary_level_name()
        if level == 'WARNING':
            logger.warning('%s', trace.summary())
        elif level == 'INFO':
            logger.info('%s', trace.summary())

    def _emit_progress(self) -> None:
        """Hand the current progress snapshot to the on_progress callback.

        A copy is passed so a consumer can stash it without aliasing our
        mutable running state.

        Also emits one INFO line per phase transition. Phase changes are
        the moments the user sees the dialog change what it's saying
        ('Building…' -> 'Downloading…'), and they're rare (a handful per
        resolve), so logging them unconditionally gives a readable
        launch-to-bootstrapped timeline from any ordinary log capture --
        without needing ``ba.assetmanager=DEBUG``, which traces every
        individual progress tick.
        """
        self._derive_aggregate_progress()
        phase = self._progress.phase
        if phase is not self._progress_phase_logged:
            self._progress_phase_logged = phase
            logger.info(
                'resolve phase -> %s at +%.2fs (%s).',
                phase.value,
                _babase.apptime() - self._progress_t_start,
                self._progress.apvernum or 'no package',
            )
        cb = self._progress_cb
        if cb is not None:
            cb(replace(self._progress))

    def _derive_aggregate_progress(self) -> None:
        """Fold per-package state into the single readout the user sees.

        Two rules, both about not showing a number until it means
        something:

        - **Builds outrank downloads.** Downloads for an early-finishing
          package overlap the builds still running, but showing both at
          once is exactly the vagueness this replaced. So while *any*
          build is outstanding the readout stays on builds; the download
          totals accumulate silently in the background.
        - **No count until every total is known.** A package's unit total
          only arrives once its build gets past 'preparing', so summing
          early would show a remaining-count that climbs as packages
          report in. Until every outstanding package has reported, we say
          'preparing' instead; after that the count only falls.

        The payoff for holding downloads back is that by the time they're
        shown, every manifest is in, so ``bytes_total`` is final -- the
        download bar is accurate and monotonic from its first frame, and
        legitimately starts partway along when downloads overlapped the
        builds.
        """
        if self._acquire_pending:
            self._progress.phase = ResolvePhase.BUILDING
            # A package "reports" when its meta-build finishes working out
            # its recipe list -- i.e. when it *starts* building, with zero
            # units done. So any report at all means work is underway.
            self._progress.build_started = bool(self._build_units)
            if self._build_units and all(
                a in self._build_units for a in self._build_pending
            ):
                # Sum over every package that has reported -- including
                # ones already finished (pinned at done==total) -- so the
                # denominator holds still and the count reaches zero.
                units = self._build_units.values()
                self._progress.build_units_done = sum(d for d, _t in units)
                self._progress.build_units_total = sum(t for _d, t in units)
            else:
                # Some package hasn't reported a total yet -> 'preparing'.
                self._progress.build_units_done = None
                self._progress.build_units_total = None
        elif self._progress.blobs_total > 0:
            # Builds done and there's transfer to show. Stays here for the
            # rest of the resolve so the final caught-up frame lands.
            self._progress.phase = ResolvePhase.DOWNLOADING
        # Otherwise leave the phase alone: nothing to download means no
        # download line at all rather than one that flashes at 100%.

    async def _run_in_pool[T](
        self,
        call: Callable[..., T],
        *args: object,
        executor: ThreadPoolExecutor | None = None,
    ) -> T:
        """Dispatch a blocking call to a thread pool (app pool by default).

        Pass ``executor`` to target a dedicated pool (e.g. the bounded
        blob-download pool) instead of the shared app threadpool.

        Central chokepoint for all our off-thread work so the shutdown
        race is handled in one place. Shutdown tears down the facilities
        this work relies on -- the threadpool (dispatch then raises
        ``cannot schedule new futures after shutdown``), the cloud
        transport and its event loop (an in-flight send gets cancelled,
        surfacing as :class:`~efro.error.CommunicationError`), etc. Any
        such failure once we're shutting down is collateral damage of
        teardown, not a real resolve/GC failure, so we translate it into
        a clean :class:`AssetResolveAbortedError` -- both proactively
        (skip the dispatch entirely if we already know we're shutting
        down) and as a backstop for the dispatch-vs-shutdown race -- so
        callers can bow out quietly. A failure raised while *not*
        shutting down is a real error and propagates unchanged.
        (``CancelledError`` is a ``BaseException``, so a genuine task
        cancellation still propagates rather than being swallowed here.)
        """
        if _babase.app.shutting_down:
            raise AssetResolveAbortedError(
                'Asset operation skipped; app is shutting down.'
            )
        loop = _babase.app.asyncio_loop
        pool = executor if executor is not None else _babase.app.threadpool
        try:
            return await loop.run_in_executor(pool, call, *args)
        except Exception as exc:
            if _babase.app.shutting_down:
                raise AssetResolveAbortedError(
                    'Asset operation aborted; app is shutting down.'
                ) from exc
            raise

    async def _run_in_pool_timed[T](
        self,
        times: LocalResolveTimes,
        stage: str,
        call: Callable[..., T],
        *args: object,
    ) -> T:
        """:meth:`_run_in_pool` on the app pool, noting where time went.

        Records how long ``call`` waited for a pool thread, how long it
        ran, how much of that run its thread actually spent on the cpu,
        and how long the logic thread took to pick the result up.
        """
        submitted = time.monotonic()
        started: list[float] = []
        ended: list[float] = []
        cpu: list[float] = []

        def _run() -> T:
            started.append(time.monotonic())
            # Cpu time is per thread, so it has to be read in here.
            cpu_start = time.thread_time()
            try:
                return call(*args)
            finally:
                cpu.append(time.thread_time() - cpu_start)
                ended.append(time.monotonic())

        # Keeps the pool's own diagnostics naming the real call.
        functools.update_wrapper(_run, call)

        try:
            return await self._run_in_pool(_run)
        finally:
            done = time.monotonic()
            start = started[0] if started else done
            end = ended[0] if ended else done
            times.pooled.append(
                (
                    stage,
                    start - submitted,
                    end - start,
                    cpu[0] if cpu else 0.0,
                    done - end,
                )
            )

    def _apply_build_progress(
        self, apvernum: ApverNum, bp: AssetPackageBuildProgress
    ) -> None:
        """Reflect a server-side build-progress update into the UI.

        The server sends structured progress (phase + optional counts +
        optional detail) while it (re)builds the requested flavors; we
        surface it as the BUILDING phase for the named package and carry
        its per-package bucket counts so the reporter can render a
        ``Building <pkg> assets (N remaining)…`` line. We deliberately do
        NOT pass the server's ``detail`` through as the display string --
        it's internal jargon (``Building N asset bucket(s)…``) and would
        also shadow the download readout once we move on; the structured
        ``phase``/``units`` are the source of truth. (``detail`` remains
        on the wire as a future escape hatch.)
        """
        # Advanced = the server reported something new since the last
        # poll. We log those at INFO (they're the server-side build
        # actually moving, and a build wait is the longest thing a user
        # ever waits on here) and the identical re-polls in between at
        # DEBUG, so a multi-minute build leaves a readable progression
        # rather than one line per second of polling.
        prev = self._build_units.get(apvernum)
        advanced = (
            bp.phase.value != self._progress_build_phase
            or prev is None
            or (bp.units_done, bp.units_total) != prev
        )
        self._progress.detail = None
        # Record this package's contribution; the readout is the sum over
        # every still-building package (see _derive_aggregate_progress).
        # A package that hasn't reported counts yet stays absent, which is
        # what holds the display on 'preparing'.
        if bp.units_done is not None and bp.units_total is not None:
            self._build_units[apvernum] = (bp.units_done, bp.units_total)
        self._progress_build_phase = bp.phase.value
        (logger.info if advanced else logger.debug)(
            'resolve build-progress %s: phase=%s units=%s/%s detail=%r'
            ' at +%.2fs.',
            apvernum,
            bp.phase.value,
            bp.units_done,
            bp.units_total,
            bp.detail,
            _babase.apptime() - self._progress_t_start,
        )
        self._emit_progress()

    def resolve_local(
        self,
        apvernums: list[ApverNum],
        optional: set[ApverNum] | None = None,
        language_only: bool = False,
    ) -> ResolveResult:
        """Synchronously register the best LOCAL flavor of each package.

        A package in ``optional`` that has no usable local flavor is
        skipped rather than failing the call; the returned
        ``apvernums`` holds only those actually registered. Any other
        package failing raises :class:`AssetResolveError` and nothing
        is registered.

        ``language_only`` registers each package's ``language/<locale>``
        bucket and nothing else -- usable before graphics are up, since
        it never consults the texture profile. Registration replaces a
        package's whole bucket set, so a later full call supersedes it.

        A downloads-disabled, fully-synchronous resolve: for each apvernum it
        registers the desired flavor when that flavor's blobs are already on
        disk (cache ∪ bundle), else -- for builtin packages -- the bundled
        fallback. No network, executor, or asyncio, so it is safe to call
        from the boot path *before any asset loads* -- so builtin assets come
        up at their ideal flavor on warm starts instead of loading a fallback
        that a later downloading resolve has to swap back out.

        Shares the per-package scan/finalize, accumulation, and register/pin
        with the async :meth:`resolve`; it differs only in doing no downloads
        and running inline rather than on the threadpool. Does not persist the
        cache manifest (it registers only already-present blobs; a later
        downloading :meth:`resolve` owns the on-disk manifest).

        Must be called on the logic thread.
        """
        assert _babase.in_logic_thread()
        locale = _babase.app.locale.current_locale
        # Language-only registers just the strings (see
        # load_bundled_language): unlike the other buckets they need no
        # graphics, so they can come up before the texture profile is
        # knowable. The full resolve later replaces this registration.
        desired = (
            {'language': self._language_coord(locale)}
            if language_only
            else self._desired_coords(locale)
        )
        resolved: list[ApverNum] = []
        results: list[_OneResult] = []
        scan = _LocalScan()
        for apvernum in apvernums:
            try:
                result = self._resolve_one_local(apvernum, desired, scan)
            except AssetResolveError as exc:
                if optional is None or apvernum not in optional:
                    raise
                # Expected on some devices; e.g. a store bundle carries
                # only the native texture flavor of these, which a gpu
                # lacking it can't use. A later downloading resolve
                # fetches a flavor it can.
                logger.info(
                    'Bundled package %s not usable locally (%s);'
                    ' leaving it to a downloading resolve.',
                    apvernum,
                    exc,
                )
                strip_exception_tracebacks(exc)
                continue
            resolved.append(apvernum)
            results.append(result)
        register_specs, manifest_pkgs, fell_back_by_pkg = (
            self._accumulate_results(resolved, results)
        )
        fell_back = _flatten_fell_back(fell_back_by_pkg)
        _babase.register_asset_package_buckets(register_specs)
        self._pin(manifest_pkgs)
        self._reload_language()
        skipped = len(apvernums) - len(resolved)
        logger.info(
            'Registered %d builtin package(s) at best-local flavor%s%s%s.',
            len(resolved),
            ' (language only)' if language_only else '',
            f' ({len(fell_back)} on fallback)' if fell_back else '',
            f'; {skipped} left to download' if skipped else '',
        )
        return ResolveResult(apvernums=resolved, fell_back=fell_back)

    def get_package_strings(
        self, apvernum: ApverNum, locale: Locale
    ) -> dict[str, 'str | StringSelector']:
        """Per-locale language-string values for an already-resolved package.

        Returns ``{logical-name: value}`` (a plain ``str`` or a
        :class:`~bacommon.loctext.StringSelector`) read from the package's
        resolved ``language/<locale>`` blob -- the Python side of what the
        native ``ReloadLanguage`` consumes, for the language-agnostic
        (``LangStr``) doc-ui decode path. ``locale`` must be the one the package
        was :meth:`resolve`\\ d for (the coord is ``language/<locale.value>``,
        matching the ``_desired_coords`` bucket map).

        Reads local blobs only (no network); does blocking file IO, so call
        it off the logic thread. Missing/absent data fails soft -- an empty
        map -- leaving the caller's decode to surface per-string sentinels.
        """
        return self.get_package_language_data(apvernum, locale)[0]

    def get_package_language_data(
        self, apvernum: ApverNum, locale: Locale
    ) -> tuple[
        dict[str, 'str | StringSelector'],
        dict[str, dict[str, str]],
        dict[str, 'str | StringSelector'],
    ]:
        """All three language-blob sections for an already-resolved package.

        Returns ``(values, param_kinds, components)`` -- the string
        values :meth:`get_package_strings` returns, plus the display
        param-kinds map (``{name: {param: kind-expression}}``) and the
        build-embedded formatter components, both needed for a decode
        context to render spec'd params (``{size|data_size}``) rather
        than passing the raw value through. Same IO/threading/fail-soft
        contract as :meth:`get_package_strings` (one blob read serves
        all three sections).
        """
        # Deferred: keep bacommon.langstr out of babase's module-load graph.
        from bacommon.langstr import (
            parse_language_blob,
            parse_language_param_kinds,
            parse_language_components,
        )

        coord = self._language_coord(locale)

        # The language flavor-manifest hash: downloaded packages live in the
        # cache manifest, builtin ones in the bundle manifest.
        cached = self._load_manifest().packages.get(apvernum)
        fm_hash = (
            cached.flavor_manifests.get(coord) if cached is not None else None
        )
        if fm_hash is None:
            fm_hash = self._read_bundle_manifest().get(apvernum, {}).get(coord)
        if fm_hash is None or not self._blob_exists(fm_hash):
            return {}, {}, {}

        # The blob lives at logical path 'language' part 'j.json' (the
        # same one native ReloadLanguage looks up).
        parts = self._read_entries(fm_hash).get('language')
        blob_hash = parts.get('j.json') if parts else None
        if blob_hash is None:
            return {}, {}, {}
        data = self._read_blob(blob_hash)
        if data is None:
            return {}, {}, {}
        text = data.decode()
        return (
            parse_language_blob(text),
            parse_language_param_kinds(text),
            parse_language_components(text),
        )

    @staticmethod
    def _reload_language() -> None:
        """(Re)build the native language string table from the registered
        ``language`` buckets.

        Called right after any bucket commit (boot ``resolve_local``,
        construct-mode resolve, an elective language switch), so the
        native table always tracks the currently-registered locale flavor
        — a resolve that swaps ``language/<locale>`` is immediately
        reflected in on-screen text via the resulting language-change
        cascade.
        """
        from babase._asset_packages import loaded_asset_package_apvernums

        # The resolved locale's wire value drives native CLDR plural
        # selection for language-string evaluation; its number data
        # drives native display formatting (durations, sizes).
        resolved = _babase.app.locale.current_locale.resolved
        _babase.reload_language(
            loaded_asset_package_apvernums(),
            resolved.locale.value,
            decimal_mark=resolved.decimal_mark,
            duration_separator=resolved.duration_separator,
        )

    # ---------------------------------------------------------------------
    # Resolve internals.

    async def _resolve(
        self,
        apvernums: list[ApverNum],
        allow_downloads: bool,
        on_download_starting: Callable[[], None] | None = None,
        language: Locale | None = None,
    ) -> ResolveResult:
        # An explicit target locale (used by an elective language switch
        # to resolve a flavor *before* committing it) overrides the active
        # one; otherwise resolve for the current locale.
        if language is None:
            language = _babase.app.locale.current_locale
        now = time.time()
        # Log the exact dimensions being asked for (and the test seed, if
        # any) alongside the packages: this line is the client end of the
        # resolve transcript, and the server logs the same coordinates,
        # so the two sides can be lined up after the fact.
        logger.info(
            'Resolving %d asset-package(s) (downloads=%s, dims=%s/%s/%s%s): %s',
            len(apvernums),
            allow_downloads,
            self._texture_profile,
            self._texture_tier,
            language.value,
            f', testseed={self._testseed}' if self._testseed else '',
            ', '.join(str(a) for a in apvernums),
        )
        t_start = _babase.apptime()

        # Warm fast-path: if every desired flavor is already local, resolve
        # the whole set in a single off-thread pass — no per-package round-
        # trips, no download machinery, no network. The per-package async
        # path below is used only when something must actually be fetched.
        times = LocalResolveTimes()
        offline = await self._run_in_pool_timed(
            times,
            'local scan',
            self._resolve_offline_sync,
            apvernums,
            language,
            times,
        )
        if offline is not None:
            register_specs, manifest_pkgs, fell_back_by_pkg = offline
            mode = 'offline'
        else:
            # Something isn't fully local. Signal the caller a download is
            # starting (progress UI), then run the per-package path which
            # scans, fetches if allowed, and falls back as appropriate.
            if allow_downloads and on_download_starting is not None:
                on_download_starting()
            register_specs, manifest_pkgs, fell_back_by_pkg = (
                await self._resolve_online(apvernums, language, allow_downloads)
            )
            mode = 'online'
        fell_back = _flatten_fell_back(fell_back_by_pkg)

        # Commit point: everything resolved + landed on disk. Register all
        # buckets into native in one atomic swap, then persist the manifest.
        # The native commit runs off-thread: converting thousands of
        # entries and building the touched packages' flat listings is
        # real work on a weak phone, resolves now also run mid-game
        # (background character-media acquisition), and the registry is
        # built for concurrent registration.
        await self._run_in_pool_timed(
            times,
            'native register',
            _babase.register_asset_package_buckets,
            register_specs,
        )
        # Pin everything we just told the engine about — never retracted
        # this process lifetime (GC-/cap-immune).
        self._pin(manifest_pkgs)
        # Record these as loaded so _reload_language merges any
        # newly-resolved package's strings into the native table -- and a
        # later locale switch re-resolves them. Builtins are skipped.
        # pylint: disable-next=cyclic-import
        from babase._asset_packages import register_resolved_apvernums

        register_resolved_apvernums(apvernums)
        # Rebuilding the native string table re-reads and re-parses
        # every loaded package's language blob on the logic thread, so
        # only do it when this commit actually registered strings; a
        # package with no language bucket (character art) changes
        # nothing the table would see.
        if any(
            coord.startswith('language/') for _apv, coord, _e in register_specs
        ):
            t_reload = time.monotonic()
            self._reload_language()
            times.inline.append(
                ('language reload', time.monotonic() - t_reload)
            )
        await self._run_in_pool_timed(
            times, 'manifest write', self._commit_manifest, manifest_pkgs, now
        )

        # A resolve with nothing to download is all local work and
        # should be quick; when it isn't, say which part was slow.
        if mode == 'offline':
            trace = self._active_trace
            summary = times.summary(
                trace.label if trace is not None else '(unlabeled)',
                apvernums,
                _babase.apptime() - t_start,
                pool=(
                    f'{busy_workers(_babase.app.threadpool)} busy of'
                    f' {live_thread_count(_babase.app.threadpool)} threads,'
                    f' {queue_depth(_babase.app.threadpool)} queued'
                ),
                modding=_babase.app.plugins.user_code_summary(),
            )
            if summary is not None:
                logger.warning('%s', summary)

        # Remember what is now fully in place so asking again is free
        # (see _already_resolved). Done last, so a commit that failed
        # partway leaves nothing marked.
        desired = self._desired_coords(language)
        for apvernum in apvernums:
            if fell_back_by_pkg.get(apvernum):
                self._settled_coords.pop(apvernum, None)
            else:
                self._settled_coords[apvernum] = desired

        logger.info(
            'Resolved %d package(s): %d bucket(s) registered%s'
            ' (%s, %.0f ms, %d blob(s)/%.1f MB downloaded).',
            len(apvernums),
            len(register_specs),
            f', {len(fell_back)} fell back' if fell_back else '',
            mode,
            (_babase.apptime() - t_start) * 1000.0,
            self._progress.blobs_done,
            self._progress.bytes_done / (1024.0 * 1024.0),
        )
        self._report_flavor_quality(allow_downloads, fell_back_by_pkg)
        return ResolveResult(
            apvernums=list(apvernums),
            fell_back=fell_back,
            downloaded=mode == 'online',
        )

    def _report_flavor_quality(
        self,
        allow_downloads: bool,
        fell_back_by_pkg: dict[ApverNum, dict[str, str]],
    ) -> None:
        """Tell the player when they are (or stop being) on reduced assets.

        Fires only on a *successful, downloads-allowed* resolve. Those two
        qualifiers are what make this safe to word as "still building":

        - ``allow_downloads`` excludes the pre-network bootstrap resolve,
          which is exactly where the bundled profile fallback legitimately
          gets used. A device whose real ideal flavor *is* the bundled
          fallback has desired == selected, so it never trips this either.
        - Reaching here at all means the resolve committed, so this can't
          fire on a half-finished or errored one.

        Degradation is tracked per package across the whole session
        (``_fallback_apvernums``): this resolve's per-package results are
        folded in, and the flag/messages key off the resulting *union*.
        That's what makes the all-clear honest — a clean resolve of some
        unrelated package (say, one inbox message's assets) can't declare
        victory while the boot packages are still showing preview-tier
        textures. It clears only once every package resolved this session
        is at its requested quality — which the background retry loop
        (kicked below) actively works toward instead of leaving the
        upgrade to land at whatever random moment next re-resolves.

        The flag lives in app-config so a degradation can be resolved on
        a later run: nothing clears it at startup; the boot resolve
        re-seeds the session state and either shows the green all-clear
        itself (its packages all came back ideal — the common next-launch
        case, no retry loop needed) or leaves the state degraded and the
        retry loop takes over. Packages from a previous session that
        aren't resolved again simply aren't in use, so they don't hold
        the flag hostage.
        """
        if not allow_downloads:
            return

        # Fold this resolve's outcome into the session-wide picture.
        # Every resolved apvernum has an entry (possibly empty), so
        # recoveries clear their slots here too.
        for apvernum, fell_back in fell_back_by_pkg.items():
            if fell_back:
                self._fallback_apvernums[apvernum] = dict(fell_back)
            else:
                self._fallback_apvernums.pop(apvernum, None)
        now_showing = bool(self._fallback_apvernums)

        # Keep working toward full quality in the background whenever
        # anything is degraded -- including the steady no-transition case
        # (e.g. a next-launch boot resolve that came back still-preview
        # with the flag already set from last session).
        if now_showing:
            self._ensure_quality_retry_task()

        # Function-local by convention (modules never import their own
        # top-level package at module scope).
        from babase import _builtinassets

        cfg = _babase.app.config
        was_showing = bool(cfg.get(_FALLBACK_ASSETS_CONFIG_KEY, False))
        if now_showing == was_showing:
            # Nothing to say, and nothing to write -- don't churn the
            # config file on every boot of a steady state.
            return

        strs = _builtinassets.strings.assets
        if now_showing:
            cfg[_FALLBACK_ASSETS_CONFIG_KEY] = True
            _babase.screenmessage(
                strs.requested_quality_assets_building,
                color=(1.0, 1.0, 0.0),
            )
        else:
            del cfg[_FALLBACK_ASSETS_CONFIG_KEY]
            _babase.screenmessage(
                strs.all_assets_requested_quality,
                color=(0.0, 1.0, 0.0),
            )
        cfg.commit()

    def _ensure_quality_retry_task(self) -> None:
        """Start the background full-quality retry loop if not running.

        Idempotent; called from every downloads-allowed resolve that
        leaves something degraded. The task exits when nothing is
        degraded anymore (or at shutdown), and a later degradation
        simply spawns a fresh one — which also resets the backoff, so a
        newly-degraded package gets checked promptly.
        """
        assert _babase.in_logic_thread()
        if self._quality_retry_active or _babase.app.shutting_down:
            return
        self._quality_retry_active = True
        _babase.app.create_async_task(
            self._quality_retry_loop(), name='asset full-quality retry'
        )

    async def _quality_retry_loop(self) -> None:
        """Periodically re-resolve packages stuck on fallback quality.

        Runs while any resolved package is registered on fallback-quality
        flavors, re-resolving exactly those packages so the requested
        tier is picked up as soon as the server has it built — instead of
        the upgrade landing at whatever arbitrary later moment happens to
        trigger a resolve (which read as random to users). Exponential
        backoff between attempts, jittered so a fleet of clients
        recovering from the same cold pin doesn't poll in lockstep.

        Each attempt is a full normal resolve, so success flows through
        the standard commit: flavors swap in atomically, and
        ``_report_flavor_quality`` shows the green all-clear / clears the
        persistent flag only when the *union* of degraded packages
        actually empties. ``background=True`` keeps these attempts queued
        behind any interactive resolve, and no progress callback is
        passed, so retries are invisible unless they succeed.

        A failed attempt (offline, server trouble) just extends the
        backoff — the resolve's own logging covers the details. The task
        exits once nothing is degraded or the app is shutting down.
        """
        delay = _QUALITY_RETRY_MIN_SECONDS
        try:
            while True:
                await asyncio.sleep(delay * random.uniform(0.9, 1.1))
                if _babase.app.shutting_down:
                    return
                targets = sorted(self._fallback_apvernums)
                if not targets:
                    return
                logger.info(
                    'Retrying full-quality resolve for %d degraded'
                    ' package(s): %s.',
                    len(targets),
                    ', '.join(str(a) for a in targets),
                )
                try:
                    await self.resolve(
                        targets, background=True, label='full-quality retry'
                    )
                except AssetResolveAbortedError:
                    return
                except AssetResolveError as exc:
                    logger.debug(
                        'Full-quality retry resolve failed (%s);'
                        ' will retry later.',
                        exc,
                    )
                    strip_exception_tracebacks(exc)
                if not self._fallback_apvernums:
                    # The resolve's commit already handled the all-clear.
                    return
                delay = min(delay * 2.0, _QUALITY_RETRY_MAX_SECONDS)
        finally:
            self._quality_retry_active = False

    def on_wanted_packages_changed(self) -> None:
        """A new package became wanted by something on screen.

        Called from the native layer (``_hooks.wanted_asset_packages_changed``)
        the first time a displayed character definition finds one of
        its packages unregistered. Starts the background acquirer if
        it isn't running and wakes it if it is.
        """
        assert _babase.in_logic_thread()
        if self._wanted_wake is not None:
            self._wanted_wake.set()
        self._ensure_wanted_task()

    def _ensure_wanted_task(self) -> None:
        if self._wanted_task_active or _babase.app.shutting_down:
            return
        self._wanted_task_active = True
        _babase.app.create_async_task(
            self._wanted_loop(), name='asset wanted-package acquirer'
        )

    def _on_wanted_connectivity_changed(self, connected: bool) -> None:
        """Connectivity came (back) up: transient failures get a fresh go."""
        if not connected:
            return
        for apvernum in list(self._wanted_backoff):
            self._wanted_backoff.pop(apvernum, None)
            self._wanted_next_try.pop(apvernum, None)
        if self._wanted_wake is not None:
            self._wanted_wake.set()
        self._ensure_wanted_task()

    async def _wanted_loop(self) -> None:
        """Resolve wanted packages in the background, one at a time.

        Wanted packages are the ones something on screen is drawing
        a standin for (character-skins.md, lazy media). Each attempt
        is a normal single-package ``background=True`` resolve, so it
        queues behind any interactive resolve and its commit bumps
        the registry generation the holders watch -- the real art
        shows the next frame. Success goes straight on to the next
        candidate (most recently wanted first); failures put that
        package on a cooldown sized by the error class. The task
        exits once nothing is wanted (entries expire when nothing
        re-notes them) or at shutdown.
        """
        try:
            if self._wanted_wake is None:
                self._wanted_wake = asyncio.Event()
            self._register_wanted_connectivity()
            while not _babase.app.shutting_down:
                self._wanted_wake.clear()
                wanted = [
                    (ApverNum(apvernum), age)
                    for apvernum, age in _babase.take_wanted_asset_packages(
                        _WANTED_MAX_AGE_SECONDS
                    )
                ]
                if not wanted:
                    return
                now = time.monotonic()
                candidates = sorted(
                    (age, apvernum)
                    for apvernum, age in wanted
                    # (Wanted entries can originate from json a modded
                    # host streamed; junk ids never resolve.)
                    if apvernum > 0
                    and self._wanted_next_try.get(apvernum, 0.0) <= now
                )
                if not candidates:
                    # Everything wanted is cooling down (or junk); wait
                    # for the soonest cooldown, a wake, or a while.
                    soonest = min(
                        (
                            self._wanted_next_try.get(apvernum, now)
                            for apvernum, _age in wanted
                        ),
                        default=now,
                    )
                    delay = min(max(soonest - now, 0.5), 30.0)
                    try:
                        await asyncio.wait_for(
                            self._wanted_wake.wait(), timeout=delay
                        )
                    except asyncio.TimeoutError:
                        pass
                    continue
                apvernum = candidates[0][1]
                try:
                    await self.resolve(
                        [apvernum], background=True, label='wanted package'
                    )
                except AssetResolveAbortedError:
                    return
                except AssetResolveError as exc:
                    self._note_wanted_failure(apvernum, exc)
                    strip_exception_tracebacks(exc)
                    continue
                self._wanted_next_try.pop(apvernum, None)
                self._wanted_backoff.pop(apvernum, None)
                logger.info(
                    'Acquired wanted asset-package %s in the background.',
                    apvernum,
                )
        finally:
            self._wanted_task_active = False

    def _register_wanted_connectivity(self) -> None:
        if self._wanted_connectivity_reg is not None:
            return
        plus = _babase.app.plus
        if plus is None:
            return
        self._wanted_connectivity_reg = (
            plus.cloud.on_connectivity_changed_callbacks.register(
                self._on_wanted_connectivity_changed
            )
        )

    def _note_wanted_failure(
        self, apvernum: ApverNum, exc: AssetResolveError
    ) -> None:
        now = time.monotonic()
        if exc.code in _WANTED_HARD_FAIL_CODES:
            delay = _WANTED_HARD_FAIL_SECONDS
            logger.info(
                'Wanted asset-package %s is unavailable (%s); not'
                ' retrying for a while.',
                apvernum,
                exc.code.value,
            )
            # Ones that will never come right (not just not yet: signing
            # in can fix the auth ones) let what's waiting on them give
            # up and show as broken.
            if exc.code in _WANTED_UNAVAILABLE_CODES:
                _babase.note_asset_package_unavailable(apvernum)
        else:
            delay = self._wanted_backoff.get(
                apvernum, _WANTED_TRANSIENT_MIN_SECONDS * 0.5
            )
            delay = min(delay * 2.0, _WANTED_TRANSIENT_MAX_SECONDS)
            self._wanted_backoff[apvernum] = delay
            logger.debug(
                'Wanted asset-package %s resolve failed (%s); retrying'
                ' in %.0fs.',
                apvernum,
                exc,
                delay,
            )
        self._wanted_next_try[apvernum] = now + delay * random.uniform(0.9, 1.1)

    def _resolve_offline_sync(
        self,
        apvernums: list[ApverNum],
        language: Locale,
        times: LocalResolveTimes | None = None,
    ) -> _ResolveAccum | None:
        """Resolve the whole set from local state, in one off-thread pass.

        Returns the accumulated ``(register_specs, manifest_pkgs,
        fell_back)`` when *every* desired flavor for *every* apvernum is
        already complete locally (the warm path — no network, no per-package
        round-trips). Returns ``None`` if anything is missing, in which case
        the caller falls back to the per-package online path (which handles
        downloads + builtin fallback exactly as before). Synchronous; runs
        in a single executor hop.

        If ``times`` is passed, how long the pass spent checking blobs on
        disk is noted there.
        """
        desired = self._desired_coords(language)
        results: list[_OneResult] = []
        scan = _LocalScan()
        try:
            for apvernum in apvernums:
                local, missing = self._scan_local(apvernum, desired, scan)
                if missing:
                    # Not fully local; let the online path handle this set
                    # (download desired flavors / builtin fallback / fail).
                    return None
                results.append(
                    self._finalize_one(
                        apvernum,
                        desired,
                        local,
                        self._is_builtin(apvernum),
                        scan,
                    )
                )
        finally:
            if times is not None:
                times.blob_checks = scan.blob_checks
                times.blob_check_seconds = scan.blob_check_seconds
        return self._accumulate_results(apvernums, results)

    async def _resolve_online(
        self, apvernums: list[ApverNum], language: Locale, allow_downloads: bool
    ) -> _ResolveAccum:
        """Resolve the set through one build pool and one download pool.

        Used when the warm fast-path can't satisfy the set locally.

        Every package that needs the network is kicked off *together*
        rather than run to completion one at a time. Two reasons:

        - **Speed.** Package N's server-side build used to wait on package
          N-1's downloads, so a multi-package bring-up serialized into a
          chain of build/download/build/download. Now all the builds
          overlap, and each package's blobs start downloading the moment
          *its* manifest lands, while other packages are still building.
          Overlapping those two is free -- builds are server CPU, downloads
          are client network.
        - **Legibility.** The user sees one countdown for all builds and
          one for all downloads, instead of a bar that restarts per
          package and never conveys overall progress.

        Failure semantics are unchanged: the builtin/bootstrap package
        falls back to its bundled flavors, everything else is
        exact-or-fail, and the commit stays all-or-nothing.
        """
        desired = self._desired_coords(language)

        # Scan every package's local state up front (off-thread, all at
        # once) so we know the full set of work before starting any of it.
        scans = await asyncio.gather(
            *[
                self._run_in_pool(
                    self._scan_local, apvernum, desired, _LocalScan()
                )
                for apvernum in apvernums
            ]
        )
        locals_by_id = {
            apvernum: local
            for apvernum, (local, _missing) in zip(apvernums, scans)
        }
        needs_net = [
            apvernum
            for apvernum, (_local, missing) in zip(apvernums, scans)
            if allow_downloads and missing
        ]

        # Everything below reports into one aggregate readout.
        self._build_pending = set(needs_net)
        self._acquire_pending = set(needs_net)
        self._build_units = {}
        self._emit_progress()

        downloaded = await self._acquire_all(needs_net, language)

        # Finalize per package (desired-if-complete, else builtin
        # fallback), then fold into the shared accumulator.
        results = await asyncio.gather(
            *[
                self._run_in_pool(
                    self._finalize_one,
                    apvernum,
                    desired,
                    {**locals_by_id[apvernum], **downloaded.get(apvernum, {})},
                    self._is_builtin(apvernum),
                    # Fresh: the scans above predate the downloads.
                    _LocalScan(),
                )
                for apvernum in apvernums
            ]
        )
        return self._accumulate_results(apvernums, list(results))

    async def _acquire_all(
        self, apvernums: list[ApverNum], language: Locale
    ) -> dict[ApverNum, dict[str, str]]:
        """Run every package's resolve+fetch concurrently; collect coords.

        Returns ``apvernum -> coord->flavor-manifest-hash`` for what each
        package obtained from the server (absent/empty when a builtin
        package fell back to bundled flavors).

        A failure in one package dooms the whole resolve, but siblings are
        already in flight; we surface the first failure untouched and strip
        the rest so their tracebacks don't leave reference cycles behind
        (the same terminal-consumer duty ``_fetch_blobs`` performs).
        """
        if not apvernums:
            return {}
        acquired = await asyncio.gather(
            *[self._acquire_one(apvernum, language) for apvernum in apvernums],
            return_exceptions=True,
        )
        out: dict[ApverNum, dict[str, str]] = {}
        first_exc: BaseException | None = None
        for apvernum, result in zip(apvernums, acquired):
            if isinstance(result, BaseException):
                if first_exc is None:
                    first_exc = result
                elif isinstance(result, Exception):
                    strip_exception_tracebacks(result)
                continue
            out[apvernum] = result
        if first_exc is not None:
            raise first_exc
        return out

    async def _acquire_one(
        self, apvernum: ApverNum, language: Locale
    ) -> dict[str, str]:
        """Resolve one package's manifests, then fetch its blobs.

        The per-package half of the global flow: wait out this package's
        server-side build, then hand its blobs to the shared download
        pool. Returns the coords obtained from the server, or an empty map
        when the builtin package fell back to its bundled flavors.
        """
        is_builtin = self._is_builtin(apvernum)
        try:
            pkg = await self._tier1_manifests_with_retries(apvernum, language)
        except AssetResolveAbortedError:
            # App is shutting down -- not a resolve failure; don't
            # fall back to bundled, just abandon the whole resolve.
            self._mark_build_done(apvernum, acquired=True)
            raise
        except AssetResolveError as exc:
            # The builtin/bootstrap package must still come up offline;
            # other packages are exact-or-fail. Log the underlying
            # reason either way (it's otherwise swallowed).
            logger.warning('%s: online resolve failed (%s).', apvernum, exc)
            self._mark_build_done(apvernum, acquired=True)
            if not is_builtin:
                raise
            strip_exception_tracebacks(exc)
            return {}

        # Built, but not yet 'acquired' -- _fetch_blobs still has to
        # register this package's byte totals, and the phase must not flip
        # to downloading before it does.
        self._mark_build_done(apvernum, acquired=False)
        await self._fetch_blobs(pkg)
        return pkg.coords

    def _mark_build_done(self, apvernum: ApverNum, *, acquired: bool) -> None:
        """Retire one package from the build readout.

        Pins its unit count at done==total rather than dropping it, so the
        aggregate denominator stays put and the countdown walks to zero.
        Removing it instead would make the total shrink as packages land,
        and the count would stop partway (at whatever the stragglers still
        owed) instead of reaching 0.
        """
        units = self._build_units.get(apvernum)
        if units is not None:
            self._build_units[apvernum] = (units[1], units[1])
        self._build_pending.discard(apvernum)
        if acquired:
            self._acquire_pending.discard(apvernum)
        self._emit_progress()

    @staticmethod
    def _accumulate_results(
        apvernums: list[ApverNum], results: list[_OneResult]
    ) -> _ResolveAccum:
        """Fold per-package results into the resolve accumulator.

        Builds ``(register_specs, manifest_pkgs, fell_back)`` from the
        :class:`_OneResult` for each apvernum. Shared by every resolve path
        (offline fast-path, online, and the synchronous boot resolve).
        """
        register_specs: list[
            tuple[ApverNum, str, dict[str, dict[str, str]]]
        ] = []
        manifest_pkgs: dict[ApverNum, dict[str, str]] = {}
        fell_back: dict[ApverNum, dict[str, str]] = {}
        for apvernum, result in zip(apvernums, results):
            manifest_pkgs[apvernum] = result.coords
            for coord in result.coords:
                register_specs.append((apvernum, coord, result.entries[coord]))
            fell_back[apvernum] = result.fell_back
        return register_specs, manifest_pkgs, fell_back

    def _pin(self, manifest_pkgs: dict[ApverNum, dict[str, str]]) -> None:
        """Pin resolved packages + flavor-manifest hashes (GC-/cap-immune).

        Once pinned, an apvernum and its flavor-manifest blobs are never
        retracted for this process lifetime. Shared by the sync + async
        resolve commits.
        """
        for apvernum, coords in manifest_pkgs.items():
            self._pinned_apvernums.add(apvernum)
            self._pinned_fm_hashes.update(coords.values())

    def _resolve_one_local(
        self, apvernum: ApverNum, desired: dict[str, str], scan: _LocalScan
    ) -> _OneResult:
        """Best-local resolve of one package: scan local + finalize.

        The fully-synchronous, no-download core (no executor, no Tier-1):
        picks the desired flavor when its blobs are local, else (builtin
        only) the bundled fallback, else raises. Building block of
        :meth:`resolve_local`; ``available`` is just the local coords.
        """
        local, _missing = self._scan_local(apvernum, desired, scan)
        return self._finalize_one(
            apvernum, desired, local, self._is_builtin(apvernum), scan
        )

    def _scan_local(
        self, apvernum: ApverNum, desired: dict[str, str], scan: _LocalScan
    ) -> tuple[dict[str, str], set[str]]:
        """Local coord→hash map + which desired buckets aren't fully local.

        Off-thread; reads the bundle + cache manifests and the referenced
        flavor-manifest blobs.
        """
        local = self._local_coords(apvernum, scan)
        missing: set[str] = set()
        for bucket, coord in desired.items():
            fm_hash = local.get(coord)
            if fm_hash is None or self._flavor_entries(fm_hash, scan) is None:
                missing.add(bucket)
        return local, missing

    def _finalize_one(
        self,
        apvernum: ApverNum,
        desired: dict[str, str],
        available: dict[str, str],
        is_builtin: bool,
        scan: _LocalScan,
    ) -> _OneResult:
        """Per-bucket flavor selection + registry-entry read. Off-thread.

        For each bucket: the desired flavor if its blobs are all present
        (``available`` = local ∪ just-downloaded), else — builtin package
        only — the bundled fallback flavor, else raise. Reads the chosen
        flavor's flavor-manifest to build the ``{logical_path: data-hash}``
        entries.
        """
        coords: dict[str, str] = {}
        entries: dict[str, dict[str, dict[str, str]]] = {}
        fell_back: dict[str, str] = {}
        for bucket, desired_coord in desired.items():
            # Best acceptable flavor we actually have: the desired one,
            # else a cheaper texture tier (the server serves one while
            # the requested tier builds; a better one may also just be
            # sitting in our cache from a previous session). Ranked
            # best-first, so this picks the same winner regardless of
            # whether it arrived now or was already local.
            chosen: str | None = None
            chosen_hash: str | None = None
            chosen_entries: dict[str, dict[str, str]] | None = None
            for cand in self._flavor_candidates(bucket, desired_coord):
                cand_hash = available.get(cand)
                if cand_hash is None:
                    continue
                chosen_entries = self._flavor_entries(cand_hash, scan)
                if chosen_entries is not None:
                    chosen = cand
                    chosen_hash = cand_hash
                    break
            if (
                chosen is not None
                and chosen_hash is not None
                and chosen_entries is not None
            ):
                coords[chosen] = chosen_hash
                entries[chosen] = chosen_entries
                if chosen != desired_coord:
                    fell_back[desired_coord] = chosen
                continue
            if is_builtin:
                fallback = self._fallback_coord(bucket)
                fb_hash = (
                    available.get(fallback) if fallback is not None else None
                )
                fb_entries = (
                    self._flavor_entries(fb_hash, scan)
                    if fb_hash is not None
                    else None
                )
                if (
                    fallback is not None
                    and fb_hash is not None
                    and fb_entries is not None
                ):
                    coords[fallback] = fb_hash
                    entries[fallback] = fb_entries
                    fell_back[desired_coord] = fallback
                    continue
            raise AssetResolveError(
                f'{apvernum}: bucket {bucket!r}: neither the desired flavor'
                f' ({desired_coord}) nor a usable fallback is available.'
            )
        return _OneResult(coords=coords, entries=entries, fell_back=fell_back)

    def _local_coords(
        self, apvernum: ApverNum, scan: _LocalScan
    ) -> dict[str, str]:
        """Locally-known ``coord -> flavor-manifest hash`` (bundle ∪ cache).

        The cache's (downloaded/ideal) hash supersedes the bundle's for a
        coord -- but ONLY when that cached flavor is actually complete on
        disk. The writable cache can have blobs pruned out from under a
        committed entry (e.g. the cache-ninja prunes random cache files
        before spinup), so a cached flavor-manifest pointing at now-missing
        files must NOT shadow the bundle's complete copy of the same coord;
        it has to fall through to it. The bundle is read-only and never
        pruned, so it is a reliable floor for builtin packages -- surviving
        a flavor-manifest that references nonexistent files is a core
        design constraint of the asset system.

        Coords the bundle doesn't carry are taken from the cache as-is
        (there's no floor to fall through to); their completeness is
        checked downstream by :meth:`_scan_local` / :meth:`_finalize_one`.
        """
        if scan.bundle is None:
            scan.bundle = self._read_bundle_manifest()
        if scan.manifest is None:
            scan.manifest = self._load_manifest()
        coords: dict[str, str] = {}
        coords.update(scan.bundle.get(apvernum, {}))
        pkg = scan.manifest.packages.get(apvernum)
        if pkg is not None:
            for coord, fm_hash in pkg.flavor_manifests.items():
                if (
                    coord not in coords
                    or self._flavor_entries(fm_hash, scan) is not None
                ):
                    coords[coord] = fm_hash
        return coords

    def _read_bundle_manifest(self) -> dict[ApverNum, dict[str, str]]:
        """Parse the bundled ``ba_data/manifest.json`` → apvernum→coords→hash.

        Served natively (the manifest may live inside an archive such
        as the apk); absence means the build ships no bundled CAS.
        """
        text = _babase.bundled_asset_manifest_text()
        if text is None:
            return {}
        try:
            manifest = json.loads(text)
        except Exception as exc:
            logger.exception('Error parsing bundle manifest.')
            strip_exception_tracebacks(exc)
            return {}
        # Keyed by numeric id (as text, being json object keys).
        return {
            ApverNum(int(key)): entry.get('flavor_manifests', {})
            for key, entry in manifest.get('asset_package_versions', {}).items()
        }

    def _flavor_entries(
        self, fm_hash: str, scan: _LocalScan
    ) -> dict[str, dict[str, str]] | None:
        """A flavor's registry entries, or None if it isn't fully present.

        Fully present means its flavor-manifest blob and every data blob
        that names. The entries are ``{logical_path: {part: data-hash}}``
        (a null asset is ``{}``). Answered once per ``scan``.
        """
        if fm_hash not in scan.flavors:
            scan.flavors[fm_hash] = self._flavor_entries_uncached(fm_hash, scan)
        return scan.flavors[fm_hash]

    def _flavor_entries_uncached(
        self, fm_hash: str, scan: _LocalScan
    ) -> dict[str, dict[str, str]] | None:
        fm_data = self._read_blob(fm_hash, hide_bundle=True)
        if fm_data is None:
            return None
        try:
            parsed = json.loads(fm_data)
        except Exception as exc:
            logger.exception('Error reading flavor-manifest %s.', fm_hash)
            strip_exception_tracebacks(exc)
            return None
        infos: dict[str, dict[str, dict]] = parsed['e']
        # Timed as a whole: this is the part that touches storage once
        # per blob, so it is where a slow disk shows up.
        t_start = time.monotonic()
        try:
            if not all(
                self._present(comp['h'], comp['s'])
                for info in infos.values()
                for comp in info.values()
            ):
                return None
        finally:
            scan.blob_checks += sum(len(info) for info in infos.values())
            scan.blob_check_seconds += time.monotonic() - t_start
        return {
            p: {part: comp['h'] for part, comp in info.items()}
            for p, info in infos.items()
        }

    def _read_entries(self, fm_hash: str) -> dict[str, dict[str, str]]:
        """Read a flavor-manifest blob → ``{logical_path: data-blob hash}``.

        Caller must know the flavor is complete (it was registered, or
        :meth:`_flavor_entries` returned it).
        """
        fm_data = self._read_blob(fm_hash)
        assert fm_data is not None
        parsed = json.loads(fm_data)
        # logical_path -> {part -> data-hash}. A null asset is {}.
        return {
            p: {part: comp['h'] for part, comp in info.items()}
            for p, info in parsed['e'].items()
        }

    @staticmethod
    def _validate_manifest_shape(
        apvernum: ApverNum, coord: str, parsed: dict
    ) -> None:
        """Refuse a downloaded flavor-manifest from an older layout epoch.

        Ingestion-time shape validation: nothing else guards
        server-too-old — a mid-rollout server (or its serve-stale cache)
        handing us an older-epoch manifest would otherwise silently miss
        every lookup AND poison our writable cache until manually
        cleared (exactly what happened in the decision-#35 reshape
        rollout, 2026-07-19). Raising here (before any write) means a
        mismatched manifest is never committed. Discriminator: every
        part key is ``<role>.<format>`` in the current epoch, so any
        dotless part key marks a pre-#35 manifest; this check must move
        in lockstep with any future shape change.
        """
        for info in parsed['e'].values():
            for part in info:
                if '.' not in part:
                    raise AssetResolveError(
                        f'{apvernum}: server manifest for {coord!r} is from'
                        f' an older layout epoch (part {part!r}); refusing'
                        f' to ingest. The server may be mid-update; retry'
                        f' later.'
                    )

    async def _tier1_manifests_with_retries(
        self, apvernum: ApverNum, language: Locale
    ) -> _PkgManifests:
        """Run :meth:`_tier1_manifests`, retrying transient failures.

        The resolve crosses two network hops (us -> node -> master) and
        a single dropped packet on either one otherwise fails the whole
        acquire (seen in the wild 2026-08-06: master served its answer
        in under a second but the response never reached the node).
        Only clearly-transient failures are retried -- a comm error on
        our own hop or the server's ``INTERNAL`` code (which is also
        what the node reports for comm errors on *its* hop). Structured
        outcomes that a retry can't change (auth/access/too-old/content
        errors, unknown ids, bad dimensions) surface immediately.

        Retries are bounded by time, not by count: we keep retrying
        while a stall is younger than :meth:`_resolve_stall_budget`
        seconds. Quick failures (a closed endpoint) then get several
        tries, while slow ones (a long node wait, a hung send) get few
        or none, so an interactive user never sits through minutes of
        retries. Headless servers get a much longer budget, since
        nobody is waiting on them and giving up kills the whole hosted
        game (seen 2026-11-22: prod hosted games died at boot after ~12s
        of a transient transport outage).

        The budget covers a *stall*, not the whole build: a failure that
        arrives after the server's build visibly advanced since our
        previous failure starts the clock over. A long cold build on a
        struggling server can drop several polls along the way without
        being in any real trouble, and giving up on it throws away a
        build that is still getting somewhere (seen 2026-10-05 against
        an overloaded dev server). A hard ceiling on total attempts
        keeps this finite whatever the server reports.
        """
        attempt = 1
        budget = self._resolve_stall_budget()
        stall_start = time.monotonic()
        total_attempts = 0
        max_total_attempts = 30
        # Units the server had reported done as of our last failure;
        # None until we've had one.
        done_at_last_failure: int | None = None
        while True:
            trace = self._active_trace
            start = time.monotonic()
            try:
                result = await self._tier1_manifests(apvernum, language)
                if trace is not None:
                    trace.tier1_attempts.append(
                        Tier1Attempt(
                            apvernum, attempt, time.monotonic() - start, 'ok'
                        )
                    )
                return result
            except AssetResolveAbortedError:
                raise
            except AssetResolveError as exc:
                if trace is not None:
                    trace.tier1_attempts.append(
                        Tier1Attempt(
                            apvernum,
                            attempt,
                            time.monotonic() - start,
                            _attempt_outcome(exc),
                        )
                    )
                transient = exc.code is (
                    AssetPackageResolveError.INTERNAL
                ) or isinstance(exc.__cause__, CommunicationError)
                total_attempts += 1
                units = self._build_units.get(apvernum)
                done = units[0] if units is not None else 0
                if (
                    done_at_last_failure is not None
                    and done > done_at_last_failure
                ):
                    # The build moved since we last failed; this is a
                    # fresh stall, not the same one continuing. (Its
                    # clock starts at this attempt's start, the last
                    # moment we know things were moving.)
                    attempt = 1
                    stall_start = start
                done_at_last_failure = done
                delay = min(2.0 * attempt, 10.0)
                stalled = time.monotonic() - stall_start
                if (
                    not transient
                    or stalled + delay > budget
                    or total_attempts >= max_total_attempts
                ):
                    raise
                logger.info(
                    '%s: transient resolve failure (attempt %d, stalled'
                    ' %.0fs of %.0fs); retrying in %.0fs (%s).',
                    apvernum,
                    attempt,
                    stalled,
                    budget,
                    delay,
                    exc,
                )
                # We're consuming this exception; strip its traceback so
                # frame locals don't linger in a reference cycle.
                strip_exception_tracebacks(exc)
                await asyncio.sleep(delay)
                attempt += 1

    def _resolve_stall_budget(self) -> float:
        """Seconds a resolve may stay stalled on transient failures.

        See :meth:`_tier1_manifests_with_retries`.
        """
        return 120.0 if _babase.app.env.headless else 30.0

    async def _tier1_manifests(
        self, apvernum: ApverNum, language: Locale
    ) -> _PkgManifests:
        """One Tier-1 resolve: poll until built, write the flavor-manifests.

        The *first* half of acquiring a package. Returns what the server
        resolved plus what still has to be fetched; the fetching itself is
        driven globally (see :meth:`_fetch_blobs`) so every package's blobs
        share one pool instead of draining one package at a time.

        Raises :class:`AssetResolveError` on any resolve failure.
        """
        # Downloads route through the connected node, which comes up a beat
        # after boot; wait briefly for it rather than failing a resolve
        # that raced the connection.
        await self._wait_for_node()
        trace = self._active_trace
        if trace is not None:
            trace.phase = f'tier-1 resolve {apvernum}'
        # Capture the signed-in account handle on the logic thread; the
        # off-thread send enters its context so the resolve carries our
        # account (see _resolve_tier1). None → anonymous (PROD/public).
        plus = _babase.app.plus
        primary = plus.accounts.primary if plus is not None else None
        # Resolve, polling while the master is (re)building the requested
        # flavors. While build_progress is set the manifest isn't ready;
        # render the progress and re-send the same resolve (same nonce)
        # after a short wait until it resolves to a manifest (or errors).
        while True:
            response = await self._run_in_pool(
                self._resolve_tier1, apvernum, language, primary
            )
            if response.build_progress is None:
                break
            self._apply_build_progress(apvernum, response.build_progress)
            if trace is not None:
                trace.phase = f'server building {apvernum}'
            poll_start = time.monotonic()
            await asyncio.sleep(_BUILD_POLL_INTERVAL_SECONDS)
            if trace is not None:
                trace.build_poll_seconds += time.monotonic() - poll_start
        if response.error is not None:
            msg = f'{apvernum}: {response.error}'
            code = response.error_code
            # Raise a specific subclass for the cases callers branch on
            # (e.g. construct-mode prompting for sign-in). Carry the
            # server's raw message too so callers can show its wording.
            errcls = AssetResolveError
            if code is not None:
                errcls = _RESOLVE_ERROR_TYPES.get(code, AssetResolveError)
            raise errcls(msg, code, response.error, response.error_package)
        if not response.buckets:
            raise AssetResolveError(f'{apvernum}: resolve returned no buckets.')

        _note_pending_deletion(apvernum, response)

        # Reject anything substituted on a capability axis before we
        # commit a byte of it (tier substitution is expected; profile /
        # render_space substitution is a server bug).
        self._validate_served_coords(
            apvernum, response.buckets.keys(), language
        )

        # Digest the served manifests off-thread: parsing a big
        # package's flavor manifests is tens of milliseconds on a weak
        # phone, and resolves now also run mid-game (background
        # character-media acquisition), where a logic-thread stall is
        # a frame hitch.
        coords, fm_writes, data_needed = await self._run_in_pool(
            self._digest_tier1_buckets, apvernum, response.buckets
        )

        if fm_writes:
            await asyncio.gather(
                *[
                    self._run_in_pool(self._cas_write, h, d)
                    for h, d in fm_writes.items()
                ]
            )

        return _PkgManifests(
            apvernum=apvernum,
            coords=coords,
            needed=data_needed,
            # Only meaningful if something actually needs fetching; a
            # fully-local package legitimately has neither.
            token=response.token,
        )

    def _digest_tier1_buckets(
        self, apvernum: ApverNum, buckets: dict[str, ResolvedFlavorManifest]
    ) -> tuple[dict[str, str], dict[str, bytes], dict[str, int]]:
        """Parse a Tier-1 response's flavor manifests (pool thread).

        Returns ``(coord -> fm hash, fm blobs to write, data hash ->
        size)``. Only the filesystem-presence check and pure parsing
        happen here; nothing touches subsystem state.
        """
        coords: dict[str, str] = {}
        fm_writes: dict[str, bytes] = {}
        data_needed: dict[str, int] = {}
        for coord, flavor_manifest in buckets.items():
            coords[coord] = flavor_manifest.hash
            # Dedupe by hash: a flavor-manifest blob is often shared across
            # coords (e.g. an empty 'constant' and 'language/eng').
            if not self._present(
                flavor_manifest.hash, len(flavor_manifest.data)
            ):
                fm_writes[flavor_manifest.hash] = flavor_manifest.data
            parsed = json.loads(flavor_manifest.data)
            self._validate_manifest_shape(apvernum, coord, parsed)
            # The manifest carries only canonical content identity (hash +
            # size); a blob's transfer encoding is negotiated per /casblob
            # download (see _acquire_data_blob), not recorded here.
            for info in parsed['e'].values():
                for comp in info.values():
                    data_needed[comp['h']] = comp['s']
        return coords, fm_writes, data_needed

    async def _fetch_blobs(self, pkg: _PkgManifests) -> None:
        """Fetch whatever of one package's blobs isn't already here.

        The *second* half of acquiring a package, and deliberately not
        bound to it: every package's fetches run through the one shared
        download pool, so a late-resolving package's blobs queue behind
        an early one's instead of waiting for a whole separate batch.

        Blobs claimed here are recorded globally, so two packages
        referencing the same blob (common for shared flavor-manifests)
        fetch it once rather than racing to fetch it twice.
        """
        # The node can drop between the manifest phase (which waits for
        # it) and here -- our blobs may have queued behind another
        # package's in the shared pool. No-op when connected; otherwise
        # this spends the same budget the manifest phase would have,
        # which beats failing the resolve over a blip and making the user
        # press Retry.
        #
        # Deliberately before `to_fetch` is computed: an await between
        # that and the claim below would let a sibling package list the
        # same blobs and double-fetch them.
        await self._wait_for_node()

        to_fetch = [
            (h, s)
            for h, s in pkg.needed.items()
            if h not in self._fetch_claimed and not self._present(h, s)
        ]
        if not to_fetch:
            self._acquire_pending.discard(pkg.apvernum)
            self._emit_progress()
            return
        trace = self._active_trace
        if trace is not None:
            trace.phase = 'fetching blobs'
            if trace.fetch_started_at is None:
                trace.fetch_started_at = time.monotonic()
        if pkg.token is None:
            raise AssetResolveError(
                f'{pkg.apvernum}: resolve returned no download token.'
            )
        base_url = self._node_base_url()
        if base_url is None:
            raise AssetResolveError(
                f'{pkg.apvernum}: not connected to a node; cannot download.'
            )
        token_header = self._encode_token(pkg.token)

        # Claim before the first await: another package's task may reach
        # here while we're suspended, and must see these as taken.
        #
        # Deliberately *after* the bail-outs above (all synchronous, so
        # the no-await invariant still holds). Claiming first meant a
        # missing token or a node lost mid-resolve left blobs claimed
        # but never downloaded, and a claimed-but-absent blob is skipped
        # by the filter above -- so the Retry the user is about to press
        # would quietly no-op instead of fetching them.
        self._fetch_claimed.update(h for h, _s in to_fetch)

        # Progress: bump the running totals, then count each blob off as
        # its fetch completes (each _fetch resumes on the logic thread
        # after the off-thread fetch, so updating progress there is safe).
        # These totals are global across the resolve; the display only
        # surfaces them once every build has finished (see _emit_progress).
        self._progress.blobs_total += len(to_fetch)
        self._progress.bytes_total += sum(s for _h, s in to_fetch)
        # Totals are in; this package is fully acquired. Once the last one
        # clears, the readout flips to downloading with a complete (and
        # therefore monotonic) byte total.
        self._acquire_pending.discard(pkg.apvernum)
        self._emit_progress()

        # A pinned host (basn, beef) that keeps a shared CAS root
        # provides our blobs there instead: one request, then we link to
        # them rather than downloading a copy of our own.
        host_root = self._host_cas_blobs_root()
        if host_root is not None:
            await self._link_blobs_from_host(
                pkg, host_root, token_header, to_fetch, trace
            )
            return

        # gather() surfaces only the first failure to our caller;
        # sibling fetches failing after that get consumed *inside*
        # gather with tracebacks (and thus ref cycles) intact. So
        # be the terminal consumer for those ourselves: first
        # failure propagates untouched, later ones are stripped and
        # swallowed (the resolve is already doomed at that point).
        have_failure = False

        async def _fetch(h: str, s: int) -> None:
            nonlocal have_failure
            try:
                attempts = await self._run_in_pool(
                    self._acquire_data_blob,
                    base_url,
                    token_header,
                    (h, s),
                    executor=self._download_executor(),
                )
                if trace is not None:
                    trace.blob_done(attempts, ok=True)
            except Exception as exc:
                if trace is not None and isinstance(exc, _BlobFetchError):
                    trace.blob_done(exc.attempts, ok=False)
                # Un-claim so a later resolve retries this blob. Claims
                # exist to stop two packages fetching the same blob at
                # once; a blob that failed is not on disk, so leaving it
                # claimed makes every subsequent resolve -- including the
                # user pressing Retry -- silently skip it (_fetch_blobs
                # filters on `claimed or present`) and believe it has
                # content it never downloaded.
                self._fetch_claimed.discard(h)
                if have_failure:
                    strip_exception_tracebacks(exc)
                    return
                have_failure = True
                raise
            self._progress.blobs_done += 1
            self._progress.bytes_done += s
            self._emit_progress()

        await asyncio.gather(*[_fetch(h, s) for h, s in to_fetch])

    @staticmethod
    def _host_cas_blobs_root() -> str | None:
        """Shared CAS root a pinned transport host fills for us, if any."""
        plus = _babase.app.plus
        if plus is None:
            return None
        # (plus may be untyped in builds without it -- e.g. the
        # base-featureset spinoff test -- so pin the expected type here
        # to satisfy mypy's return-Any check, as with the node-url
        # getters below.)
        root: str | None = plus.cloud.get_host_cas_blobs_root()
        return root

    async def _link_blobs_from_host(
        self,
        pkg: _PkgManifests,
        host_root: str,
        token_header: str,
        to_fetch: list[tuple[str, int]],
        trace: ResolveTrace | None,
    ) -> None:
        """Have our pinned host provide blobs; link to them in its root.

        The host places each blob in its shared root (and keeps it there
        while our session lives); we symlink our writable-cache entry to
        it, so the bytes exist once per host rather than once per
        instance. Our cache GC only ever removes the links.
        """
        plus = _babase.app.plus
        assert plus is not None
        try:
            missing: set[str] = set(
                await self._run_in_pool(
                    plus.cloud.ensure_host_cas_blobs,
                    dict(to_fetch),
                    token_header,
                )
            )
        except Exception:
            # Un-claim so a later resolve retries (see _fetch_blobs).
            self._fetch_claimed.difference_update(h for h, _s in to_fetch)
            raise

        failed: list[str] = []
        for h, s in to_fetch:
            ok = h not in missing and await self._run_in_pool(
                self._link_host_blob, host_root, h, s
            )
            if not ok:
                failed.append(h)
                self._fetch_claimed.discard(h)
                continue
            self._progress.blobs_done += 1
            self._progress.bytes_done += s
            self._emit_progress()
        if trace is not None:
            trace.phase = 'linked host blobs'
        if failed:
            raise AssetResolveError(
                f'{pkg.apvernum}: pinned host could not provide'
                f' {len(failed)} of {len(to_fetch)} blob(s)'
                f' (first: {failed[0]}).'
            )

    def _link_host_blob(self, host_root: str, filehash: str, size: int) -> bool:
        """Link our writable-cache entry to a blob in the host's root.

        Off-thread. False if the host's copy isn't there at the size we
        expect. Atomic (link to a temp name, then rename over).
        """
        target = assetcas.cas_blob_path(host_root, filehash)
        try:
            if os.path.getsize(target) != size:
                return False
        except OSError:
            return False
        dest = self._writable_blob_path(filehash)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = f'{dest}.lnk{random.randrange(1 << 30)}'
        try:
            os.symlink(target, tmp)
            os.replace(tmp, dest)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        return True

    def _resolve_tier1(
        self,
        apvernum: ApverNum,
        language: Locale,
        primary: AccountV2Handle | None,
    ) -> ResolveAssetPackageResponse:
        """Blocking Tier-1 resolve via the connected node. Off-thread.

        ``primary`` is the signed-in account handle (captured on the logic
        thread by the caller) or None. We send the resolve *within* its
        context manager so the request carries our account: entering the
        handle sets the active-handle thread-local that drives the
        account-session-channel sidecar basn reads. Without it the resolve
        goes out anonymous and non-public (DEV/TEST) versions fail with an
        auth error even when signed in. A None primary sends anonymously
        (only PROD/public versions resolve).
        """
        plus = _babase.app.plus
        if plus is None:
            raise AssetResolveError(
                'plus subsystem unavailable; cannot resolve asset packages.'
            )
        msg = ResolveAssetPackageMessage(
            apverid=apvernum,
            language=language,
            texture_profile=self._texture_profile,
            texture_tier=self._texture_tier,
            build_number=_babase.app.env.engine_build_number,
            testseed=self._testseed,
        )
        # A transport-level hiccup (node mid-rollout, flaky link, etc.)
        # surfaces as CommunicationError. Convert it to an AssetResolveError
        # so the per-package handler can do the right thing -- fall back to
        # bundled flavors for the builtin/bootstrap package, exact-or-fail
        # for the rest -- with a clean logged reason rather than an
        # unhandled traceback. (Server-side resolve errors arrive as
        # structured fields on the response and are handled by the caller.)
        try:
            if primary is not None:
                with primary:
                    response = plus.cloud.send_message(msg)
            else:
                response = plus.cloud.send_message(msg)
        except CommunicationError as exc:
            raise AssetResolveError(
                f'{apvernum}: communication error during resolve: {exc}'
            ) from exc
        assert isinstance(response, ResolveAssetPackageResponse)
        return response

    def _node_connect_address(self) -> str | None:
        """The IP our transport reached the connected node at, or None.

        Callable from any thread.
        """
        plus = _babase.app.plus
        if plus is None:
            return None
        address: str | None = plus.cloud.get_connected_node_address()
        return address

    def _node_base_url(self) -> str | None:
        """Base url for fetches from the connected basn node, or None.

        Scheme mirrors the transport session's security (``https`` for
        wss, ``http`` for insecure ws) so blob fetches avoid TLS exactly
        when the transport does; blob integrity comes from CAS sha256
        verification, not the channel.
        """
        plus = _babase.app.plus
        if plus is None:
            return None
        # plus.cloud is a soft-loaded interface (Any to the base layer),
        # so pin the expected type here to satisfy mypy's return-Any check.
        url: str | None = plus.cloud.get_connected_node_base_url()
        return url

    async def _wait_for_node(self) -> None:
        """Wait (up to a timeout) for a connected node to download through.

        No-op if already connected. Registers a connectivity-changed
        callback (rather than polling) so we proceed the instant the node
        connects. On timeout we return anyway and let the subsequent
        resolve/fetch fail with a clear "not connected" error.
        """
        if self._node_base_url() is not None:
            return
        # Don't hold up a quit: with no node coming back this would sit
        # on its full timeout, and a resolve in flight during shutdown is
        # abandoned anyway (AssetResolveAbortedError).
        if _babase.app.shutting_down:
            return
        plus = _babase.app.plus
        if plus is None:
            return

        event = asyncio.Event()

        def _on_changed(connected: bool) -> None:
            # When connectivity comes up the node address is already set
            # (the connected primary session is assigned before the
            # connectivity-changed signal fires).
            if connected and self._node_base_url() is not None:
                event.set()

        reg = plus.cloud.on_connectivity_changed_callbacks.register(_on_changed)
        trace = self._active_trace
        if trace is not None:
            trace.node_wait_begin()
        timed_out = False
        try:
            # Re-check now that we're registered, in case it connected
            # between the initial check and the registration.
            if self._node_base_url() is None:
                await asyncio.wait_for(event.wait(), timeout=_NODE_WAIT_SECONDS)
        except asyncio.TimeoutError:
            timed_out = True
        finally:
            if trace is not None:
                trace.node_wait_end(timed_out)
            # Hold `reg` until here so the callback stays registered for the
            # whole wait; dropping it unregisters (CallbackSet is
            # weakref-based).
            del reg

    async def _maybe_log_tls_diagnostics(self, exc: Exception) -> None:
        """Log one-shot diagnostics if a resolve died on TLS cert verify.

        Our node certs are renewed weekly, so 'certificate verify
        failed' from a client almost always means a wrong system clock
        or a TLS-intercepting middlebox (antivirus 'https scanning',
        school/work proxies, DPI). Both are invisible in the bare
        traceback; log absolute clock values, the node's clock fetched
        over plain http (immune to the TLS tampering itself), and the
        TLS environment so a pasted user log can tell them apart.
        Best-effort; never raises.
        """
        import ssl

        # Walk the cause/context chain for a cert-verify error.
        seen: set[int] = set()
        cur: BaseException | None = exc
        found: ssl.SSLCertVerificationError | None = None
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            if isinstance(cur, ssl.SSLCertVerificationError):
                found = cur
                break
            cur = cur.__cause__ or cur.__context__
        if found is None:
            return

        base_url = self._node_base_url()
        try:
            details = await self._run_in_pool(
                self._tls_diagnostics_blocking, base_url
            )
        except Exception as diagexc:
            details = f'diagnostics gathering failed: {diagexc!r}'
            strip_exception_tracebacks(diagexc)
        logger.warning(
            'TLS certificate verification failed talking to'
            ' node %s (%s). Diagnostics: %s.',
            base_url,
            found,
            details,
        )

    @staticmethod
    def _tls_diagnostics_blocking(base_url: str | None) -> str:
        """Gather TLS-failure diagnostic info. Off-thread; blocking.

        Returns a single human-readable summary string: local clock
        (UTC + local timezone), local-minus-node clock skew measured
        via a plain-http Date header from the node (nodes are
        NTP-synced, and plain http works even on networks where TLS is
        being tampered with), and the OpenSSL/root-cert setup in use.
        """
        import ssl
        from datetime import datetime, UTC
        from email.utils import parsedate_to_datetime

        bits: list[str] = []
        now = datetime.now(UTC)
        bits.append(f'utc-now={now.isoformat(timespec='seconds')}')
        bits.append(
            f'local-now={now.astimezone().isoformat(timespec='seconds')}'
        )
        if base_url is not None:
            try:
                host = base_url.split('://', 1)[-1]
                response = _babase.app.net.urllib3pool.request(
                    'GET', f'http://{host}/', timeout=5.0, retries=False
                )
                # getlist, not get: duplicate Date headers happen in the
                # wild (our own nodes currently send two) and get() would
                # comma-join them into an unparseable mess.
                date_headers = response.headers.getlist('Date')
                if date_headers:
                    nodetime = parsedate_to_datetime(date_headers[0])
                    if nodetime.tzinfo is None:
                        # RFC 5322 '-0000' parses as naive but means UTC.
                        nodetime = nodetime.replace(tzinfo=UTC)
                    # Compare against a fresh local reading (the request
                    # itself may have taken a while). Date-header
                    # granularity is 1s, which is plenty: we care about
                    # minutes-to-years of skew, not sub-second.
                    skew = (datetime.now(UTC) - nodetime).total_seconds()
                    bits.append(f'local-clock-minus-node-clock={skew:+.1f}s')
                else:
                    bits.append('node-clock=unavailable (no Date header)')
            except Exception as exc:
                bits.append(f'node-clock=unavailable ({exc!r})')
                strip_exception_tracebacks(exc)
        bits.append(f'openssl={ssl.OPENSSL_VERSION}')
        bits.append(f'ssl-cert-file={os.environ.get('SSL_CERT_FILE')}')
        try:
            import certifi

            # getattr: __version__ exists at runtime but not in some
            # type-stub sets, and a diagnostics line isn't worth a hard
            # dependency on either.
            certifi_ver = getattr(certifi, '__version__', '?')
            bits.append(f'certifi={certifi_ver}')
        except ImportError:
            bits.append('certifi=unavailable')
        return '; '.join(bits)

    @staticmethod
    def _encode_token(token: securedata.Archive) -> str:
        """Encode a capability token for the ``X-Asset-Token`` header."""
        return assetcas.encode_asset_token(token)

    # ---------------------------------------------------------------------
    # CAS blob IO (off-thread; blocking).

    def _present(self, filehash: str, size: int) -> bool:
        """Is this CAS blob already present at the expected size?

        Probes the writable cache root and (unless bundle reuse is
        disabled for the resolve in flight) the bundle store.
        Present-but-wrong-size counts as absent so it gets
        refetched/overwritten. The free size check is a cheap catch
        for external truncation/tampering, not a content proof.
        """
        if assetcas.blob_present([self._writable_assets_root], filehash, size):
            return True
        if self._bundle_hidden:
            return False
        return self._bundled_blob_size(filehash) == size

    def _acquire_data_blob(
        self,
        base_url: str,
        token_header: str,
        blob: tuple[str, int],
    ) -> list[BlobAttempt]:
        """Fetch one data blob from the node and atomically write it.

        Returns how each attempt went (for the resolve's trace); on
        failure raises ``_BlobFetchError``, which carries the same.

        ``blob`` is ``(canonical-hash, canonical-size)``. Delegates to the
        shared :func:`bacommon.assetcas.download_cas_blob`, which
        advertises the encodings we can decode, decodes per the encoding
        the node reports it served (``X-Cas-Compression``), then
        sha256-verifies + atomically writes the canonical bytes.
        ``base_url``'s scheme mirrors the transport session's security
        (see :meth:`_node_base_url`); integrity is guaranteed by the CAS
        hash check either way. The local cache always stores uncompressed
        blobs. Off-thread; blocking.
        """
        filehash, size = blob
        url = f'{base_url}/casblob/{filehash}'
        # The first attempt connects to the address our transport reached
        # the node at, skipping a fresh DNS lookup (those fail on flaky
        # resolvers even while the transport is fine); a retry looks the
        # host up as usual, so the two attempts take different paths.
        address = self._node_connect_address()
        attempts: list[BlobAttempt] = []
        while True:
            via_address = address is not None and not attempts
            stats = assetcas.CasDownloadStats()
            started = time.monotonic()
            try:
                assetcas.download_cas_blob(
                    _babase.app.net.urllib3pool,
                    base_url,
                    filehash,
                    size,
                    token_header=token_header,
                    dest_root=self._writable_assets_root,
                    timeout_seconds=_BLOB_DOWNLOAD_TIMEOUT_SECONDS,
                    connect_address=address if via_address else None,
                    stats=stats,
                )
                attempts.append(
                    BlobAttempt.make('ok', via_address, started, stats)
                )
                return attempts
            except assetcas.CasDownloadError as exc:
                # A structured refusal from the node (non-200, bad or
                # missing encoding header, verify failure). Not a blip;
                # retrying won't change the answer.
                attempts.append(
                    BlobAttempt.make('refused', via_address, started, stats)
                )
                raise _BlobFetchError(str(exc), attempts) from exc
            except Exception as exc:
                # Network-level failure escaping urllib3 (timeouts, reset
                # connections, dns). download_cas_blob only converts its
                # own structured errors, so these arrive raw.
                attempts.append(
                    BlobAttempt.make(
                        assetcas.classify_download_error(exc),
                        via_address,
                        started,
                        stats,
                    )
                )
                if (
                    not is_urllib3_communication_error(exc, url=url)
                    or len(attempts) >= _BLOB_DOWNLOAD_MAX_ATTEMPTS
                ):
                    raise _BlobFetchError(
                        f'casblob GET for {filehash} failed: {exc}'
                        f' (size {size}; attempts:'
                        f' {describe_blob_attempts(attempts)})',
                        attempts,
                    ) from exc
                logger.info(
                    'casblob %s: transient download failure'
                    ' (attempt %d of %d, %s); retrying in %.0fs (%s).',
                    filehash[:12],
                    len(attempts),
                    _BLOB_DOWNLOAD_MAX_ATTEMPTS,
                    describe_blob_attempts(attempts[-1:]),
                    _BLOB_DOWNLOAD_RETRY_DELAY_SECONDS,
                    exc,
                )
                # We're consuming this exception; strip its traceback so
                # frame locals don't linger in a reference cycle. This is
                # exactly the discipline that keeps urllib3's own retries
                # switched off, so it matters here.
                strip_exception_tracebacks(exc)
                # Blocking sleep is correct -- we're already off-thread
                # in a blob-download worker.
                time.sleep(_BLOB_DOWNLOAD_RETRY_DELAY_SECONDS)

    def _cas_write(self, filehash: str, data: bytes) -> None:
        """Atomically write a CAS blob into the writable root.

        Delegates to the shared :func:`bacommon.assetcas.cas_write`
        (sha256-verify, temp + ``fsync`` + ``os.replace``). Off-thread;
        blocking.
        """
        try:
            assetcas.cas_write(self._writable_assets_root, filehash, data)
        except assetcas.CasDownloadError as exc:
            raise AssetResolveError(str(exc)) from exc

    # ---------------------------------------------------------------------
    # Cache manifest IO (off-thread; blocking).

    def _load_manifest(self) -> _CacheManifest:
        path = self._manifest_path
        try:
            with open(path, encoding='utf-8') as infile:
                raw = json.loads(infile.read())
            # Check the layout epoch *before* decoding: an older epoch's
            # manifest may not even decode under the current schema (v3
            # keyed packages by string id), and that's an expected
            # upgrade, not an error.
            layout_version = raw.get('v', 1) if isinstance(raw, dict) else 1
            if layout_version != _CACHE_MANIFEST_LAYOUT_VERSION:
                # The cached flavor manifests were written at a different
                # shape epoch than this build expects; drop them
                # wholesale (packages simply re-resolve; shape-invariant
                # data blobs stay reusable by hash and orphans get swept
                # by GC).
                logger.info(
                    'Discarding asset cache manifest at layout version %s'
                    ' (current is %d).',
                    layout_version,
                    _CACHE_MANIFEST_LAYOUT_VERSION,
                )
                return self._fresh_manifest()
            manifest = dataclass_from_dict(_CacheManifest, raw)
        except FileNotFoundError:
            return self._fresh_manifest()
        except Exception as exc:
            logger.exception(
                'Error loading asset cache manifest %s; starting fresh.', path
            )
            strip_exception_tracebacks(exc)
            return self._fresh_manifest()
        return manifest

    @staticmethod
    def _fresh_manifest() -> _CacheManifest:
        """An empty cache manifest at the current layout version."""
        return _CacheManifest(layout_version=_CACHE_MANIFEST_LAYOUT_VERSION)

    def _commit_manifest(
        self, manifest_pkgs: dict[ApverNum, dict[str, str]], now: float
    ) -> None:
        """Fold the just-resolved packages into the cache manifest + persist.

        Loads the current manifest (preserving other packages' entries),
        updates each resolved package's coords + ``last_used`` and bumps
        the per-flavor-manifest-hash timestamp table, then atomically
        rewrites ``manifest.json``.
        """
        manifest = self._load_manifest()
        for apvernum, coords in manifest_pkgs.items():
            manifest.packages[apvernum] = _CachedPackage(
                flavor_manifests=dict(coords), last_used=now
            )
            for fm_hash in coords.values():
                manifest.flavor_manifest_last_used[fm_hash] = now
        self._persist_manifest(manifest)

    def _persist_manifest(self, manifest: _CacheManifest) -> None:
        path = self._manifest_path
        destdir = os.path.dirname(path)
        os.makedirs(destdir, exist_ok=True)
        data = dataclass_to_json(manifest)
        fd, tmp = tempfile.mkstemp(dir=destdir, prefix='.tmp_manifest_')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as outfile:
                outfile.write(data)
                outfile.flush()
                os.fsync(outfile.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ---------------------------------------------------------------------
    # GC / prune (shutdown-task).

    async def _run_gc(self) -> None:
        """Run one GC pass. Registered as a shutdown task in on_app_running.

        Holds the single-in-flight guard (best-effort: skips if a resolve
        is somehow still running) and dispatches the blocking mark+sweep to
        the threadpool. The threadpool is normally still alive during the
        shutdown-task phase, but a fast shutdown can tear it down first; in
        that case the dispatch surfaces as :class:`AssetResolveAbortedError`
        and we abandon the pass quietly (the next launch's GC resumes it).
        """
        try:
            try:
                await asyncio.wait_for(
                    self._gate.acquire(background=True),
                    timeout=_GC_BUSY_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                logger.warning('Asset GC skipped: subsystem busy.')
                strip_exception_tracebacks(exc)
                return
            logger.debug('Asset GC: admitted; starting sweep.')
            try:
                await self._run_in_pool(self._gc_blocking)
            finally:
                await self._gate.release()
        except AssetResolveAbortedError as exc:
            # Threadpool went away mid-GC because we're shutting down --
            # benign; the next launch's GC picks up where this left off.
            logger.debug('Asset GC abandoned; app is shutting down.')
            strip_exception_tracebacks(exc)
        except Exception as exc:
            logger.exception('Error during asset GC.')
            strip_exception_tracebacks(exc)

    def _gc_blocking(self) -> None:
        """The whole GC pass (mark + manifest rewrite + sweep). Off-thread.

        Mark computes the live blob set from the manifest survivor rule +
        the pinned set and atomically rewrites the manifest FIRST (so it
        never references a blob we're about to delete); then the writable
        CAS root is swept under a wall-clock budget. Safe to be cut off at
        any point (interleaved unlink + persisted rotating cursor ⇒ durable
        monotonic progress that converges over a run or two).
        """
        deadline = time.monotonic() + _GC_BUDGET_SECONDS

        root = self._writable_assets_root
        if not os.path.isdir(root):
            logger.debug('Asset GC: no writable CAS root; nothing to do.')
            return

        live, mark_secs = self._gc_mark()
        stats = self._gc_sweep(root, live, deadline)

        if stats.cut_off:
            logger.info(
                'Asset GC (cut off at budget): freed %d file(s) / %d bytes,'
                ' %d/%d shard(s); resuming next run at shard %02x.'
                ' mark %.3fs, sweep %.3fs.',
                stats.freed_files,
                stats.freed_bytes,
                stats.shards_done,
                _CAS_SHARD_COUNT,
                stats.next_shard,
                mark_secs,
                stats.sweep_secs,
            )
        else:
            logger.info(
                'Asset GC: freed %d file(s) / %d bytes (full sweep,'
                ' %d non-empty shard(s)). mark %.3fs, sweep %.3fs.',
                stats.freed_files,
                stats.freed_bytes,
                stats.shards_done,
                mark_secs,
                stats.sweep_secs,
            )

    def _gc_mark(self) -> tuple[set[str], float]:
        """Compute the live blob set and atomically rewrite the manifest.

        Returns ``(live_blob_hashes, mark_wall_seconds)``. The manifest is
        the source of truth, so it's rewritten here (before any sweep) to
        keep only surviving packages/refs + only-live timestamps.
        """
        start = time.monotonic()
        manifest = self._load_manifest()
        now = time.time()
        cutoff = now - _GC_CUTOFF_SECONDS

        live_fm, new_packages = self._gc_survivors(manifest, cutoff)
        live = self._gc_reachable(live_fm)

        # Prune the timestamp table to only-live flavor-manifests.
        new_fmlu = {
            h: manifest.flavor_manifest_last_used.get(h, now) for h in live_fm
        }
        self._persist_manifest(
            _CacheManifest(
                packages=new_packages,
                flavor_manifest_last_used=new_fmlu,
                layout_version=_CACHE_MANIFEST_LAYOUT_VERSION,
            )
        )
        return live, time.monotonic() - start

    def _gc_survivors(
        self, manifest: _CacheManifest, cutoff: float
    ) -> tuple[set[str], dict[ApverNum, _CachedPackage]]:
        """Apply the survivor rule → (live flavor-manifest hashes, packages).

        An apvernum entry survives iff pinned or recently used; within a
        survivor, each ``coord→hash`` ref survives iff its hash is pinned or
        recently used AND the flavor-manifest blob is still on disk
        (existence-aware: a vanished blob's ref is dropped + re-fetched
        later, and we avoid over-deleting the data of a manifest we can't
        enumerate).
        """
        live_fm: set[str] = set(self._pinned_fm_hashes)
        new_packages: dict[ApverNum, _CachedPackage] = {}
        for apvernum, pkg in manifest.packages.items():
            if not (
                apvernum in self._pinned_apvernums or pkg.last_used >= cutoff
            ):
                continue
            new_coords: dict[str, str] = {}
            for coord, fm_hash in pkg.flavor_manifests.items():
                fm_survives = (
                    fm_hash in self._pinned_fm_hashes
                    or manifest.flavor_manifest_last_used.get(fm_hash, 0.0)
                    >= cutoff
                )
                if not fm_survives or not self._blob_exists(fm_hash):
                    continue
                new_coords[coord] = fm_hash
                live_fm.add(fm_hash)
            if new_coords:
                new_packages[apvernum] = _CachedPackage(
                    flavor_manifests=new_coords, last_used=pkg.last_used
                )
        return live_fm, new_packages

    def _gc_reachable(self, live_fm: set[str]) -> set[str]:
        """Live set = live flavor-manifest blobs ∪ their reachable data blobs.

        Reachable data is discovered by reading each present flavor-manifest
        blob and collecting the data-blob hashes it references.
        """
        live: set[str] = set(live_fm)
        for fm_hash in live_fm:
            fm_data = self._read_blob(fm_hash)
            if fm_data is None:
                continue
            try:
                parsed = json.loads(fm_data)
                for info in parsed['e'].values():
                    for comp in info.values():
                        live.add(comp['h'])
            except Exception as exc:
                logger.exception(
                    'Asset GC: error reading flavor-manifest %s; skipping.',
                    fm_hash,
                )
                strip_exception_tracebacks(exc)
        return live

    def _gc_sweep(
        self, root: str, live: set[str], deadline: float
    ) -> _GcSweepStats:
        """Delete writable-root blobs not in ``live``, within the budget.

        Shards are visited in rotated order from the persisted cursor;
        unlink is interleaved with the scan (visited garbage is gone even if
        cut off) and the cursor is advanced + persisted per shard so
        progress survives a cutoff and a fixed order can't perpetually stall.
        """
        sweep_start = time.monotonic()
        freed_files = 0
        freed_bytes = 0
        shards_done = 0
        cut_off = False
        cursor = self._read_gc_cursor()
        next_shard = cursor
        for i in range(_CAS_SHARD_COUNT):
            shard = (cursor + i) % _CAS_SHARD_COUNT
            shard_hex = f'{shard:02x}'
            shard_dir = os.path.join(root, shard_hex)
            if os.path.isdir(shard_dir):
                try:
                    entries = list(os.scandir(shard_dir))
                except OSError:
                    entries = []
                for entry in entries:
                    if shard_hex + entry.name in live:
                        continue
                    try:
                        size = entry.stat().st_size
                        os.unlink(entry.path)
                        freed_files += 1
                        freed_bytes += size
                    except OSError:
                        pass
                shards_done += 1
            next_shard = (shard + 1) % _CAS_SHARD_COUNT
            self._write_gc_cursor(next_shard)
            if time.monotonic() >= deadline:
                cut_off = True
                break
        return _GcSweepStats(
            freed_files=freed_files,
            freed_bytes=freed_bytes,
            shards_done=shards_done,
            cut_off=cut_off,
            next_shard=next_shard,
            sweep_secs=time.monotonic() - sweep_start,
        )

    def _read_gc_cursor(self) -> int:
        """Read the persisted rotating shard cursor (0 if absent/invalid)."""
        try:
            with open(self._gc_cursor_path, encoding='utf-8') as infile:
                value = int(infile.read().strip(), 16)
            if 0 <= value < _CAS_SHARD_COUNT:
                return value
        except OSError, ValueError:
            pass
        return 0

    def _write_gc_cursor(self, shard: int) -> None:
        """Persist the rotating shard cursor.

        Advisory only — losing it just re-scans already-clean shards next
        run (which re-confirm-live and delete nothing), so no ``fsync`` and
        failures are swallowed.
        """
        path = self._gc_cursor_path
        destdir = os.path.dirname(path)
        try:
            os.makedirs(destdir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=destdir, prefix='.tmp_gc_')
            with os.fdopen(fd, 'w', encoding='utf-8') as outfile:
                outfile.write(f'{shard:02x}')
            os.replace(tmp, path)
        except OSError:
            pass
