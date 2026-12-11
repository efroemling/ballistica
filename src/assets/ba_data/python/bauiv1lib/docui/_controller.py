# Released under the MIT License. See LICENSE for details.
#
"""Controller functionality for DocUI."""

# This is the primary hand-written doc-ui controller module. The
# cleanly-separable pieces (the bg-thread runner and shared types)
# already live in their own modules; what remains is cohesive controller
# logic, so allow it to run a bit long.
# pylint: disable=too-many-lines

from typing import TYPE_CHECKING, assert_never
from dataclasses import dataclass, replace
from enum import Enum
import weakref
import copy
import time

from efro.util import asserttype, strip_exception_tracebacks
from efro.error import CleanError, CommunicationError
from efro.dataclassio import dataclass_to_json, dataclass_from_json
from bacommon.docui import (
    DocUIRequestTypeID,
    UnknownDocUIRequest,
    DocUIResponseTypeID,
    UnknownDocUIResponse,
    DocUIWebRequest,
    DocUIWebResponse,
)
from bacommon.docui.routes import PressSound
import bauiv1 as bui
from bauiv1lib import _builtinassets

from bauiv1lib.docui import _bgrunner, _cache, _timing
from bauiv1lib.docui._types import DocUILocalAction
from bauiv1lib.docui._menu import DocUIMenuWindow
from bauiv1lib.docui._popuptext import DocUIPopupTextWindow
from bauiv1lib.docui._popupwindow import DocUIPopupWindow
from bauiv1lib.docui._window import DocUIWindow
from bauiv1lib.docui._windowoptions import WindowOptions
from bauiv1lib.docui._windowstate import DocUIMainWindowState

if TYPE_CHECKING:
    from typing import Any, Callable, Literal

    import bacommon.docui.v2
    from bacommon.docui import DocUIRequest, DocUIResponse
    from bacommon.docui.routes import DocUIRoute
    from bacommon.langstr import LangStrSpec
    import bacommon.clienteffect as clfx
    from bacommon.locale import Locale

    from bauiv1lib.docui._host import DocUIPageHost
    from bauiv1lib.docui._panes import PageGeometries, PaneMode

    from bauiv1lib.docui import prep


class _WinState(Enum):
    """Per-window state."""

    FETCHING_FRESH_REQUEST = 0
    REDISPLAYING_OLD_STATE = 1
    REFRESHING = 2
    ERRORED = 3
    IDLE = 4


@dataclass
class _WinData:
    state: _WinState
    refresh_timer: bui.AppTimer | None = None

    #: Held while a fresh request is out, so live root-ui values (a
    #: toolbar meter getting a server push) can't jump ahead of what
    #: the response's effects animate. Running those effects takes its
    #: own pause through their end, so this one just has to cover the
    #: round trip; it goes when the window's state moves on.
    root_ui_pause: bui.RootUIUpdatePause | None = None

    #: Our locale when a fetch went out. Responses are cached under the
    #: current locale, so one answering a request from before a language
    #: switch must not be cached (it would sit under the new locale's
    #: key in the old language).
    fetch_locale: Locale | None = None


#: How long content can take to arrive after its window appears before
#: its scale-in transitions play at full length. Transitions exist to
#: smooth over a wait; content arriving sooner gets proportionally
#: quicker ones, down to none at all for content that is there at once.
_FULL_TRANSITION_WAIT = 0.2


def _transition_scale(shown_time: float | None) -> float:
    """Transition-timing scale for content arriving now (see prep_page).

    Measured from ``shown_time`` (a ``time.monotonic()`` value; None
    means unknown, so full speed).
    """
    if shown_time is None:
        return 1.0
    waited = time.monotonic() - shown_time
    scale = max(0.0, min(1.0, waited / _FULL_TRANSITION_WAIT))
    bui.uilog.debug(
        'Doc-ui content arrived %.3fs after its window; transition scale'
        ' %.2f.',
        waited,
        scale,
    )
    return scale


def _as_request(request: DocUIRequest | DocUIRoute) -> DocUIRequest:
    """Return the wire request for something given as a request or route."""
    from bacommon.docui.routes import DocUIRoute as RouteBase

    if not isinstance(request, RouteBase):
        return request
    wire = request.request()
    # A route decoded from an incoming request (a typed controller
    # forwarding to its server, say) needs to send along the page
    # state and trigger that came with it; route.request() alone only
    # describes the route.
    src = request.get_source_request()
    if src is not None:
        wire.state = src.state
        wire.trigger = src.trigger
    return wire


class DocUIController:
    """Manages interactions between DocUI clients and servers.

    Can include logic to handle all requests locally or can submit them
    to be handled by some server or can do some combination thereof.
    """

    class ErrorType(Enum):
        """Types of errors that can occur in request processing."""

        GENERIC = 'generic'
        UNDER_CONSTRUCTION = 'under_construction'
        COMMUNICATION_ERROR = 'communication'
        NEED_UPDATE = 'need_update'
        NOT_SIGNED_IN = 'not_signed_in'

    def fulfill_request(self, request: DocUIRequest) -> DocUIResponse:
        """Handle request fulfillment.

        Expected to be overridden by child classes.

        Be aware that this will always be called in a background thread.

        This method is expected to always return a response, even in the
        case of errors. Use
        :meth:`~bauiv1lib.docui.DocUIController.error_response()` to
        translate error conditions to responses.

        The one exception to this rule (no pun intended) is the
        :class:`efro.error.CleanError` exception. This can be raised as a
        quick and dirty way to show custom error messages. The code
        ``raise CleanError('Something broke.')`` will have the same
        effect as ``return self.error_response(custom_message='Something
        broke.')``.
        """
        raise NotImplementedError()

    def get_local_action_press_sound(self, name: str) -> PressSound:
        """What a button plays when pressed to run a local-action.

        Given the local-action's name. The default clicks; typed
        controllers answer per local-action type (see
        :meth:`bacommon.docui.routes.DocUILocalActionBase.get_press_sound`).
        """
        del name  # Unused.
        return PressSound.CLICK

    @staticmethod
    def _play_press_sound(sound: PressSound) -> None:
        match sound:
            case PressSound.CLICK:
                _builtinassets.audio.click01.get().play()
            case PressSound.SWISH:
                bui.play_swish()
            case PressSound.NONE:
                pass
            case _:
                assert_never(sound)

    def local_action(self, action: DocUILocalAction) -> None:
        """Do something locally on behalf of the doc-ui.

        Controller classes can override this to expose named actions
        that can be triggered by doc-ui button presses, responses,
        etc.

        Of course controllers can also perform arbitrary local actions
        alongside their normal request fulfillment; this is simply a way
        to do so without needing to provide actual ui pages alongside.

        Be *very* careful and focused with what you expose here,
        especially if your doc-ui pages are coming from untrusted
        sources. Generally things like launching or joining games are
        good candidates for local actions.
        """

    def fulfill_request_web(
        self, request: DocUIRequest | DocUIRoute, url: str
    ) -> DocUIResponse:
        """Fulfill a request by sending it to a webserver."""
        import bacommon.docui.v1 as dui1
        import bacommon.docui.v2 as dui2

        import urllib3.util

        request = _as_request(request)

        if not isinstance(request, (dui1.Request, dui2.Request)):
            raise RuntimeError(f'Unsupported docui request: {type(request)}')

        _timing.note_network_fulfill()

        # The v1 and v2 method enums share wire values; normalize to v1
        # for our http dispatch below.
        method = dui1.RequestMethod(request.method.value)

        upool = bui.app.net.urllib3pool

        # Allow compressed results.
        headers = urllib3.util.make_headers(accept_encoding=True)

        # Bundle our doc-ui request with some extra stuff that might
        # be relevant to a remote server (language we're using, etc.).
        webrequest = DocUIWebRequest(
            doc_ui_request=request,
            locale=bui.app.locale.current_locale,
            engine_build_number=bui.app.env.engine_build_number,
        )

        try:
            # Map docui GET requests to http GET and POST to POST.
            if method is dui1.RequestMethod.GET:
                # For GET we embed the request into a url param.
                raw_response = upool.request(
                    'GET',
                    url,
                    fields={
                        'doc_ui_web_request': dataclass_to_json(webrequest)
                    },
                    headers=headers,
                )

            elif method is dui1.RequestMethod.POST:
                # for POST we send the webrequest as json in body.
                headers['Content-Type'] = 'application/json'
                raw_response = upool.request(
                    'POST',
                    url,
                    headers=headers,
                    body=dataclass_to_json(webrequest),
                )
            elif method is dui1.RequestMethod.UNKNOWN:
                raise RuntimeError('Unknown request method.')
            else:
                assert_never(method)

            try:
                # We use 'lossy' here so response versions or elements
                # that we don't know about will come through as
                # 'Unknown' types instead of erroring completely.
                webresponse = dataclass_from_json(
                    DocUIWebResponse, raw_response.data.decode(), lossy=True
                )
                if (
                    webresponse.error is None
                    and webresponse.doc_ui_response is None
                ):
                    raise RuntimeError(
                        'Invalid webresponse includes neither error'
                        ' nor doc-ui-response.'
                    )
            except Exception as exc:
                bui.netlog.info(
                    'Error reading docui web-response.', exc_info=True
                )
                raise RuntimeError('Error reading docui web-response.') from exc

            # For now, consider all errors communication errors (should
            # result in retry buttons in some cases). Can get more
            # specific in the future for cases where retries would not
            # help.
            if raw_response.status != 200:

                # If the response bundled an error, log it.
                if webresponse.error is not None:
                    bui.netlog.info(
                        'doc-ui http request returned error: %s',
                        webresponse.error,
                    )
                return self.error_response(
                    request, self.ErrorType.COMMUNICATION_ERROR
                )

        except Exception as exc:
            # For now, consider all errors communication errors (should
            # result in retry buttons in some cases). Can get more
            # specific in the future for cases where retries would not
            # help.
            bui.netlog.info('Error in docui http request.', exc_info=True)
            strip_exception_tracebacks(exc)
            return self.error_response(
                request, self.ErrorType.COMMUNICATION_ERROR
            )

        assert webresponse.doc_ui_response is not None
        self._check_server_response(webresponse.doc_ui_response)
        return webresponse.doc_ui_response

    def fulfill_request_cloud(
        self, request: DocUIRequest | DocUIRoute, domain: str
    ) -> DocUIResponse:
        """Fulfill a request by sending it to ballistica's cloud.

        :meta private:
        """
        import bacommon.cloud

        request = _as_request(request)

        _timing.note_network_fulfill()

        bui.uilog.debug(
            'Fetching doc-ui request from cloud (domain=%r).', domain
        )

        try:
            plus = bui.app.plus
            if plus is None:
                raise RuntimeError('Plus not available.')

            account = plus.accounts.primary
            if account is not None:
                with account:
                    mresponse = plus.cloud.send_message(
                        bacommon.cloud.FulfillDocUIRequest(
                            request=request, domain=domain
                        )
                    )
            else:
                mresponse = plus.cloud.send_message(
                    bacommon.cloud.FulfillDocUIRequest(
                        request=request, domain=domain
                    )
                )
            assert isinstance(mresponse, bacommon.cloud.FulfillDocUIResponse)

            self._check_server_response(mresponse.response)
            return mresponse.response

        except CommunicationError as exc:
            # Label comm-errors so we can possibly show retry buttons.
            # Expected/transient (bad network, server hiccup), so warn
            # rather than dumping a traceback.
            # Include the cause chain: it says whether the transport
            # had no session or lost the message in flight, which is
            # what decides if a retry could have helped.
            causes: list[str] = []
            cause = exc.__cause__
            while cause is not None and len(causes) < 3:
                causes.append(f'{type(cause).__name__}: {cause}')
                cause = cause.__cause__
            causestr = ' <- '.join(causes)
            bui.uilog.warning(
                'Communication error fetching doc-ui (domain=%r): %s%s',
                domain,
                exc,
                f' [cause: {causestr}]' if causes else '',
            )
            # The chain's tracebacks reach this controller, the request
            # and (via rpcws) the whole transport session; field gc
            # reports showed those held as a cycle after dropped
            # sessions.
            strip_exception_tracebacks(exc)
            return self.error_response(
                request, self.ErrorType.COMMUNICATION_ERROR
            )
        except Exception as exc:
            # Unexpected; this is a real bug worth a full traceback.
            bui.uilog.exception(
                'Unexpected error fetching doc-ui (domain=%r).', domain
            )
            strip_exception_tracebacks(exc)
            return self.error_response(request)

    @staticmethod
    def _check_server_response(response: DocUIResponse) -> None:
        """Run diagnostics on a pristine server-supplied response.

        Called at the receipt points (cloud/web fulfillment) — before
        controllers splice in any local content — so finalization
        checks only see what the server actually sent.
        """
        import bacommon.docui.v2 as dui2

        from bauiv1lib.docui import _resolve

        if isinstance(response, dui2.Response):
            _resolve.check_finalization_leaks(response)

    def _v2_response_error(
        self, request: DocUIRequest, response: bacommon.docui.v2.Response
    ) -> ErrorType | None:
        """The error page to show in place of a v2 response, if any."""
        import bacommon.docui.v2 as dui2

        minbuild = response.minimum_engine_build
        if minbuild is not None and minbuild > bui.app.env.engine_build_number:
            bui.uilog.debug(
                'doc-ui response requires engine build %d but we'
                ' are %d; showing need-update prompt.',
                minbuild,
                bui.app.env.engine_build_number,
            )
            return self.ErrorType.NEED_UPDATE
        if response.status is dui2.ResponseStatus.NEED_UPDATE_ERROR:
            # The server declined us as too old without naming a build;
            # our standard prompt covers it.
            bui.uilog.debug(
                'doc-ui response says we need an update; showing'
                ' need-update prompt.'
            )
            return self.ErrorType.NEED_UPDATE
        if (
            response.status is not dui2.ResponseStatus.SUCCESS
            and not response.page.rows
        ):
            # A status-only error (bamaster sends these for
            # not-signed-in, unknown domains, and handler exceptions):
            # it has nothing to show, so show our own error page for it
            # rather than an empty one, and say so (for an unknown
            # error, the cause will be in the server's log).
            bui.uilog.warning(
                'doc-ui %s request to %s got status-only response %s.',
                type(self).__name__,
                (
                    request.path
                    if isinstance(request, dui2.Request)
                    else type(request).__name__
                ),
                response.status.name,
            )
            return self._status_error_type(response.status)
        return None

    @classmethod
    def _status_error_type(
        cls, status: bacommon.docui.v2.ResponseStatus
    ) -> ErrorType:
        """The error page to show for a status-only error response."""
        import bacommon.docui.v2 as dui2

        match status:
            case dui2.ResponseStatus.NOT_SIGNED_IN_ERROR:
                return cls.ErrorType.NOT_SIGNED_IN
            case dui2.ResponseStatus.COMMUNICATION_ERROR:
                return cls.ErrorType.COMMUNICATION_ERROR
            case dui2.ResponseStatus.NEED_UPDATE_ERROR:
                return cls.ErrorType.NEED_UPDATE
            case (
                dui2.ResponseStatus.UNKNOWN_ERROR | dui2.ResponseStatus.SUCCESS
            ):
                return cls.ErrorType.GENERIC
            case _:
                assert_never(status)

    def error_response(
        self,
        request: DocUIRequest,
        error_type: ErrorType = ErrorType.GENERIC,
        custom_message: str | None = None,
    ) -> DocUIResponse:
        """Build a simple error message page.

        A message is included based on ``error_type``. Pass
        ``custom_message`` to override this.

        Messages are language-agnostic (bundled-package strings), so
        error pages localize like any other doc-ui content; a
        ``custom_message`` shows verbatim (untranslated).
        """
        import bacommon.docui.v2 as dui2
        from bacommon.langstr import LangStrSpecValue

        from bauiv1lib import _commonassets

        uiact = _commonassets.strings.actions
        uistat = _commonassets.strings.status
        uival = _commonassets.strings.values

        error_msg: LangStrSpec

        status_code = dui2.ResponseStatus.UNKNOWN_ERROR

        if custom_message is not None:
            # Literal form: arbitrary error text can contain braces.
            error_msg = LangStrSpecValue.literal(custom_message)
        elif error_type is self.ErrorType.GENERIC:
            error_msg = uistat.error_occurred.spec
        elif error_type is self.ErrorType.NEED_UPDATE:
            error_msg = uistat.need_update.spec
        elif error_type is self.ErrorType.UNDER_CONSTRUCTION:
            error_msg = uistat.under_construction.spec
        elif error_type is self.ErrorType.COMMUNICATION_ERROR:
            status_code = dui2.ResponseStatus.COMMUNICATION_ERROR
            error_msg = uistat.server_error.spec
        elif error_type is self.ErrorType.NOT_SIGNED_IN:
            status_code = dui2.ResponseStatus.NOT_SIGNED_IN_ERROR
            error_msg = uistat.must_sign_in_to_view.spec
        else:
            assert_never(error_type)

        debug = False

        # Give a retry button for comm-errors on GET requests (POSTs may
        # have unintentional side-effects so holding off on those for
        # now).
        do_retry = (
            isinstance(request, dui2.Request)
            and request.method is dui2.RequestMethod.GET
            and status_code is dui2.ResponseStatus.COMMUNICATION_ERROR
        )

        return dui2.Response(
            status=status_code,
            page=dui2.Page(
                title=uival.error.spec,
                center_vertically=True,
                rows=[
                    dui2.ButtonRow(
                        buttons=[
                            dui2.Button(
                                (uiact.retry if do_retry else uiact.ok).spec,
                                action=(
                                    dui2.Replace(
                                        asserttype(request, dui2.Request)
                                    )
                                    if do_retry
                                    else dui2.Local(close_window=True)
                                ),
                                default=True,
                                style=dui2.ButtonStyle.MEDIUM,
                                size=(130, 50),
                                padding_left=200,
                                padding_right=200,
                                padding_top=100,
                                decorations=[
                                    dui2.Text(
                                        error_msg,
                                        position=(0, 80),
                                        size=(480, 50),
                                        highlight=False,
                                        debug=debug,
                                    ),
                                ],
                                debug=debug,
                            ),
                        ],
                        center_content=True,
                        debug=debug,
                    ),
                ],
            ),
        )

    def create_window(
        self,
        request: DocUIRequest | DocUIRoute,
        *,
        transition: str | None = 'in_right',
        origin_widget: bui.Widget | None = None,
        auxiliary_style: bool = True,
        uiopenstateid: str | None = None,
        suppress_win_extra_type_warning: bool = False,
        options: WindowOptions | None = None,
    ) -> DocUIWindow:
        """Create a new window to handle a request.

        The window opens as ``options`` say; anything they leave unset
        comes from a route's own defaults (its
        :meth:`~bacommon.docui.routes.DocUIRoute.get_window_layout` and
        such), or else the general defaults (see
        :class:`~bauiv1lib.docui.WindowOptions`).
        """
        assert bui.in_logic_thread()

        options = (
            WindowOptions() if options is None else options
        ).with_route_defaults(request)
        request = _as_request(request)

        # If we've already got this exact page for this account and
        # locale, show it immediately instead of staring at a spinner.
        # We still fetch a fresh copy in the background (see
        # _apply_response), so nothing on screen is ever more than one
        # round-trip stale.
        cached = _cache.get(self, request)

        # Create a shiny new window.
        win = DocUIWindow(
            self,
            request,
            transition=transition,
            origin_widget=origin_widget,
            auxiliary_style=auxiliary_style,
            uiopenstateid=uiopenstateid,
            suppress_win_extra_type_warning=suppress_win_extra_type_warning,
            options=options,
            # A cache hit means we show its content while refreshing.
            has_had_response=cached is not None,
        )
        self._set_win_data(
            win,
            _WinData(
                (
                    _WinState.FETCHING_FRESH_REQUEST
                    if cached is None
                    else _WinState.REDISPLAYING_OLD_STATE
                ),
                fetch_locale=bui.app.locale.current_locale,
            ),
        )

        # Lock its ui and kick off a bg task to populate it.
        win.lock_ui()
        _bgrunner.submit(
            bui.CallStrict(
                self._process_request_in_bg,
                request,
                weakwin=weakref.ref(win),
                geometries=win.page_geometries(),
                idprefix=win.host_id_prefix,
                # Cached content has no delayed appearance to soften, so
                # snap it in rather than animating.
                immediate=cached is not None,
                explicit_response=cached,
                shown_time=time.monotonic(),
                timing=self._new_timing(request),
            )
        )
        return win

    def save_window_shared_state(
        self, window: DocUIWindow, state: dict
    ) -> None:
        """Called when a window shared state is being saved."""
        del window, state  # Unused.

    def restore_window_shared_state(
        self, window: DocUIWindow, state: dict
    ) -> None:
        """Called when a window shared state is being restored."""
        del window, state  # Unused.

    def get_cache_key_extra(self) -> str | None:
        """Extra identity for response caching.

        Cached responses are keyed by controller class, request,
        account and locale. A controller whose *instance* state changes
        what it returns for a given request must declare that state
        here; otherwise two instances differing in it share one cache
        entry and briefly show each other's pages.

        Return ``None`` to opt out of caching entirely, which is the
        right answer when a response depends on state that cannot be
        summarized as a string.
        """
        return ''

    def get_window_toolbar_visibility(
        self,
    ) -> Literal['menu_full', 'menu_minimal']:
        """Which toolbar our windows show.

        Everything by default. Settings-style pages reachable mid-game
        typically return ``'menu_minimal'`` unless
        ``bauiv1.in_main_menu()``, as the classic settings windows do.
        """
        return 'menu_full'

    def get_page_state_poll_interval(self) -> float | None:
        """How often to call :meth:`poll_page_state` (None = never).

        For client-local pages mirroring values that can change behind
        their back (fullscreen toggled by a hotkey, say). Polling runs
        while a window shows a page that has state and isn't waiting on
        a request.
        """
        return None

    def poll_page_state(self, window: DocUIWindow) -> dict:
        """Current values for (some of) a window's page state.

        Called every :meth:`get_page_state_poll_interval` seconds. Return
        wire-form values keyed as in the state (see
        :meth:`bacommon.docui.routes.DocUIState.key`); any differing
        from what the page holds are pushed into it, updating the
        controls showing them without rebuilding anything.
        """
        del window  # Unused.
        return {}

    @classmethod
    def get_window_extra_type_id(cls) -> str:
        """Return a string suitable for the ``window_extra_type_id`` arg to
        :meth:`~bauiv1.UIV1AppSubsystem.auxiliary_window_activate()`.

        This ensures your doc-ui window is identified distinctly from
        other doc-ui windows for navigation purposes.
        """
        # Include the full path of our controller class.
        return f'docui:{cls.__module__}.{cls.__qualname__}'

    def restore(
        self,
        win: DocUIWindow,
        *,
        last_response: DocUIResponse | None,
        has_had_response: bool,
    ) -> DocUIWindow:
        """Restore a window from previous state.

        May immediately display old results or may kick off a new
        request.
        """
        import bacommon.docui.v2 as dui2

        assert bui.in_logic_thread()

        explicit_response: DocUIResponse | None = None
        explicit_error: DocUIController.ErrorType | None = None

        if last_response is not None:
            # Re-prep our restored response so we have something to show
            # immediately. We'll then fetch an updated version in the
            # background to get the latest version.
            explicit_response = last_response
        else:
            # We have no previous response to restore. Fetch a new one.

            # If the current request is a POST, never auto-refetch. Just
            # build an error response.
            assert isinstance(win.request, dui2.Request)
            if win.request.method is dui2.RequestMethod.POST:
                # Do we want a specific error for this? Though this case
                # should be rare I think.
                explicit_error = self.ErrorType.GENERIC
            else:
                explicit_error = None

        # We're either errored or redisplaying an old state.
        if explicit_error is None:
            self._set_win_data(win, _WinData(_WinState.REDISPLAYING_OLD_STATE))
        else:
            self._set_win_data(win, _WinData(_WinState.ERRORED))

        # Lock the ui and kick off this update.
        win.lock_ui()
        _bgrunner.submit(
            bui.CallStrict(
                self._process_request_in_bg,
                win.request,
                weakwin=weakref.ref(win),
                geometries=win.page_geometries(),
                idprefix=win.host_id_prefix,
                # If this window has had a response already, snap things
                # in immediately with no transitions.
                immediate=has_had_response,
                explicit_error=explicit_error,
                explicit_response=explicit_response,
                shown_time=time.monotonic(),
                timing=self._new_timing(win.request),
            )
        )
        return win

    def replace(
        self,
        win: DocUIPageHost,
        request: DocUIRequest,
        *,
        origin_widget: bui.Widget | None = None,
        is_refresh: bool = False,
    ) -> None:
        """Kick off a request to replace existing window contents.

        A refresh (``is_refresh``) saves the window's shared state first,
        as a replace action does, so the rebuilt page comes back with
        the same selection. Without it, a refresh kicked off directly (a
        local action re-rendering its page, say) restores whatever was
        saved last -- often from when the window opened.
        """
        import bacommon.docui.v2 as dui2

        assert bui.in_logic_thread()

        if is_refresh:
            win.save_shared_state()

        win.request = request

        requesttype = request.get_type_id()

        if requesttype is DocUIRequestTypeID.V1:
            # This client no longer works in v1.
            bui.uilog.error('Got v1 doc-ui request; this is unsupported.')
            self._submit_fresh_request(
                win,
                origin_widget,
                is_refresh,
                explicit_error=self.ErrorType.GENERIC,
            )
        elif requesttype is DocUIRequestTypeID.V2:
            assert isinstance(win.request, dui2.Request)
            self._submit_fresh_request(win, origin_widget, is_refresh)
        elif requesttype is DocUIRequestTypeID.UNKNOWN:
            # Got a request type we don't know. Show a 'need a newer
            # build' error.
            assert isinstance(win.request, UnknownDocUIRequest)
            self._submit_fresh_request(
                win,
                origin_widget,
                is_refresh,
                explicit_error=self.ErrorType.NEED_UPDATE,
            )
        else:
            assert_never(requesttype)

    def _submit_fresh_request(
        self,
        win: DocUIPageHost,
        origin_widget: bui.Widget | None,
        is_refresh: bool,
        *,
        explicit_error: DocUIController.ErrorType | None = None,
    ) -> None:
        """Lock the ui and kick off a fresh request's bg processing."""

        # Timers (docui timed-actions especially) can still fire after
        # the app threadpool is torn down; bow out quietly instead of
        # erroring on submit once shutdown has begun.
        if bui.app.shutting_down:
            return

        state = (
            _WinState.ERRORED
            if explicit_error is not None
            else (
                _WinState.REFRESHING
                if is_refresh
                else _WinState.FETCHING_FRESH_REQUEST
            )
        )
        self._set_win_data(
            win,
            _WinData(
                state,
                # Only fresh requests run their response's effects.
                root_ui_pause=(
                    bui.RootUIUpdatePause()
                    if state is _WinState.FETCHING_FRESH_REQUEST
                    else None
                ),
                fetch_locale=bui.app.locale.current_locale,
            ),
        )
        win.lock_ui(origin_widget)
        _bgrunner.submit(
            bui.CallStrict(
                self._process_request_in_bg,
                win.request,
                weakwin=weakref.ref(win),
                geometries=win.page_geometries(),
                idprefix=win.host_id_prefix,
                immediate=True,
                explicit_error=explicit_error,
                timing=self._new_timing(win.request),
            )
        )

    def _new_timing(self, request: DocUIRequest) -> _timing.PageTiming:
        """Start timing a request we're about to submit for bg prep."""
        path = getattr(request, 'path', '?')
        return _timing.PageTiming(f'{type(self).__name__} {path!r}')

    def run_action(
        self,
        window: DocUIPageHost,
        widgetid: str | None,
        action: bacommon.docui.v2.Action | None,
        is_timed: bool = False,
        trigger: str | None = None,
    ) -> None:
        """Called when a button is pressed in a doc-ui.

        (Or when a timed action fires, or when an input row with an
        on-change action changes; ``trigger`` is its state key then.)
        """
        # pylint: disable=too-many-branches
        # pylint: disable=too-many-statements
        # pylint: disable=cyclic-import

        import bacommon.docui.v2 as dui

        assert bui.in_logic_thread()

        if self._refuse_if_locked(window):
            return

        widget: bui.Widget | None

        if widgetid is not None:
            # Find the associated button.
            widget = bui.widget_by_id(widgetid)
            if widget is None:
                bui.uilog.warning(
                    'DocUI button press widget not found: %s (not expected)',
                    widgetid,
                )
                return
        else:
            widget = None

        # Play error beeps on buttons with no actions assigned to let
        # the user know nothing is supposed to happen.
        if action is None:
            _builtinassets.audio.error.get().play()
            return

        action_type = action.get_type_id()

        if action_type is dui.ActionTypeID.BROWSE:
            assert isinstance(action, dui.Browse)
            if is_timed:
                # Don't let timers pop up new windows. Untrusted servers
                # would have a field-day with this.
                bui.uilog.warning(
                    'Ignoring BROWSE action (disallowed in timed actions).'
                )
            elif not isinstance(window, DocUIWindow):
                # Popups browse through their parent (a parent action),
                # so it's clear whose state goes along.
                bui.uilog.warning(
                    'Ignoring BROWSE action (disallowed in popups;'
                    ' browse from the parent instead).'
                )
                _builtinassets.audio.error.get().play()
            else:
                if action.default_sound:
                    bui.play_swish()
                browserequest = window.request_for_action(
                    action.request,
                    sets=action.sets,
                    state=action.state,
                    trigger=trigger,
                )
                if action.add_to_history:
                    window.main_window_replace(
                        lambda: self.create_window(
                            browserequest,
                            origin_widget=widget,
                            auxiliary_style=False,
                            suppress_win_extra_type_warning=True,
                            options=WindowOptions.from_browse(action),
                        )
                    )
                else:
                    # Taking our place in the history rather than adding
                    # us to it: we scale out as it scales in.
                    window.main_window_swap(
                        lambda: self.create_window(
                            browserequest,
                            transition='in_scale',
                            auxiliary_style=False,
                            suppress_win_extra_type_warning=True,
                            options=WindowOptions.from_browse(action),
                        )
                    )

        elif action_type is dui.ActionTypeID.REPLACE:
            assert isinstance(action, dui.Replace)

            # Play default click sound only if this is coming from a
            # button press (an input row firing its on-change has
            # already made its own sound).
            if widget is not None and trigger is None and action.default_sound:
                _builtinassets.audio.click01.get().play()

            # Force a state save so if our UI gets rebuilt with the same
            # IDs we'll wind up with the same selection and whatnot.
            window.save_shared_state()
            self.replace(
                window,
                window.request_for_action(
                    action.request,
                    sets=action.sets,
                    state=action.state,
                    trigger=trigger,
                ),
                origin_widget=widget,
            )

        elif action_type is dui.ActionTypeID.LOCAL:
            assert isinstance(action, dui.Local)
            if action.default_sound:
                if action.close_window:
                    # Always play close-window swish, even if we don't have
                    # a source button.
                    bui.play_swish()
                elif widget is not None and trigger is None:
                    # Only play press sounds if this is coming from a
                    # button press (not an input row's on-change, which
                    # made its own); the local-action says which.
                    self._play_press_sound(
                        PressSound.CLICK
                        if action.immediate_local_action is None
                        else self.get_local_action_press_sound(
                            action.immediate_local_action
                        )
                    )
            window.pull_page_state_values()
            if action.sets:
                window.set_page_state_values(action.sets)

            if action.close_window and isinstance(window, DocUIPopupWindow):
                self._close_popup(window, action, is_timed=is_timed)
            elif action.close_window:
                assert isinstance(window, DocUIWindow)
                self._close_window(window, action)
            elif action.close_to is not None:
                bui.uilog.warning(
                    'Ignoring doc-ui close_to %r on an action that does'
                    ' not close its window.',
                    action.close_to,
                )
            elif action.return_sets:
                bui.uilog.warning(
                    'Ignoring doc-ui return values on an action that'
                    ' does not close its window.'
                )

            self._run_immediate_effects_and_actions(
                client_effects=action.immediate_client_effects,
                local_action=action.immediate_local_action,
                local_action_args=action.immediate_local_action_args,
                widget=widget,
                window=window,
                is_timed=is_timed,
                trigger=trigger,
            )
        elif action_type is dui.ActionTypeID.MENU:
            assert isinstance(action, dui.Menu)
            # Menus pop up where someone pressed, and button presses
            # come in through run_button_action(); nothing else gets
            # to open one (timers, input rows, other menus' items).
            bui.uilog.warning('Ignoring MENU action (only allowed on buttons).')

        elif action_type is dui.ActionTypeID.POPUP_TEXT:
            assert isinstance(action, dui.PopupText)
            # As with menus: presses (buttons' and menu items') come in
            # elsewhere with their text prepped; nothing else gets to
            # pop one up.
            bui.uilog.warning(
                'Ignoring POPUP_TEXT action (only allowed on buttons'
                ' and menu items).'
            )

        elif action_type is dui.ActionTypeID.POPUP:
            assert isinstance(action, dui.Popup)
            if is_timed or trigger is not None:
                # As with browses and menus: only presses open popups.
                bui.uilog.warning(
                    'Ignoring POPUP action (only allowed on presses).'
                )
            else:
                if action.default_sound:
                    bui.play_swish()
                self._open_popup(window, widget, widgetid, action)

        elif action_type is dui.ActionTypeID.UNKNOWN:
            assert isinstance(action, dui.UnknownAction)
            bui.screenmessage('Unknown action.', color=(1, 0, 0))
            _builtinassets.audio.error.get().play()
        else:
            # Make sure we handle all options.
            assert_never(action_type)

    def run_button_action(
        self,
        window: DocUIPageHost,
        widgetid: str,
        action: bacommon.docui.v2.Action | None,
        popup: prep.MenuPrep | prep.PopupTextPrep | None,
    ) -> None:
        """Called when a doc-ui button is pressed.

        :meth:`run_action`, plus the things only a press can do: pop up
        a menu or text (``popup`` being the prepped one, for a button
        whose action is one of those).

        :meta private:
        """
        # pylint: disable=cyclic-import
        import bacommon.docui.v2 as dui
        from bauiv1lib.docui.prep import MenuPrep, PopupTextPrep

        if isinstance(action, dui.PopupText) and isinstance(
            popup, PopupTextPrep
        ):
            self._show_popup_text(widgetid, action, popup)
            return

        if not isinstance(action, dui.Menu) or not isinstance(popup, MenuPrep):
            self.run_action(window, widgetid, action)
            return
        menu = popup

        assert bui.in_logic_thread()

        if self._refuse_if_locked(window):
            return

        widget = bui.widget_by_id(widgetid)
        if widget is None:
            bui.uilog.warning(
                'DocUI button press widget not found: %s (not expected)',
                widgetid,
            )
            return

        # Nothing to show.
        if not menu.labels:
            _builtinassets.audio.error.get().play()
            return

        if action.default_sound:
            bui.play_swish()
        DocUIMenuWindow(window, widgetid, widget, menu)

    def _show_popup_text(
        self,
        widgetid: str,
        action: bacommon.docui.v2.PopupText,
        popup: prep.PopupTextPrep,
    ) -> None:
        """Pop up a popup-text action's text from a pressed button.

        (A menu's button, if the press was a menu item pick.) Unlike
        other actions this works while the window is locked: it only
        shows text, touching neither the page nor its state.
        """
        assert bui.in_logic_thread()

        widget = bui.widget_by_id(widgetid)
        if widget is None:
            bui.uilog.warning(
                'DocUI button press widget not found: %s (not expected)',
                widgetid,
            )
            return

        if action.default_sound:
            bui.play_swish()
        DocUIPopupTextWindow(widget, popup)

    def _refuse_if_locked(self, window: DocUIPageHost) -> bool:
        """Tell the user to try again if a window is locked; True if so."""
        if not window.locked:
            return False
        _builtinassets.audio.error.get().play()
        from bauiv1lib import _commonassets

        bui.screenmessage(
            _commonassets.strings.status.page_refreshing_try_again,
            color=(1, 0, 0),
        )
        return True

    def run_input_local_action(
        self,
        window: DocUIPageHost,
        widgetid: str,
        key: str,
        action: bacommon.docui.v2.Local,
        *,
        sets_state: bool = True,
    ) -> None:
        """Run an input row's local action mid-interaction.

        Like :meth:`run_action` for a Local, minus the press sound and
        the window-lock check (nothing here is a press), and with the
        row's state key passed as the local-action's trigger.

        :meta private:
        """
        assert bui.in_logic_thread()
        if action.sets and sets_state:
            window.set_page_state_values(action.sets)
        widget = bui.widget_by_id(widgetid)
        self._run_immediate_effects_and_actions(
            client_effects=action.immediate_client_effects,
            local_action=action.immediate_local_action,
            local_action_args=action.immediate_local_action_args,
            widget=widget,
            window=window,
            is_timed=False,
            trigger=key,
        )

    def input_changed(
        self,
        window: DocUIPageHost,
        widgetid: str,
        key: str,
        value: Any,
        on_change: bacommon.docui.v2.Action | None,
    ) -> None:
        """Called when an input row's value changes in a doc-ui.

        :meta private:
        """
        assert bui.in_logic_thread()

        # The row is already showing the new value; no need to push.
        window.set_page_state_values({key: value}, push=False)

        # No action means the value simply goes out with whatever this
        # page sends next.
        if on_change is not None:
            self.run_action(window, widgetid, on_change, trigger=key)

    def _open_popup(
        self,
        host: DocUIPageHost,
        widget: bui.Widget | None,
        widgetid: str | None,
        action: bacommon.docui.v2.Popup,
    ) -> None:
        """Open a popup over a window (replacing any it has).

        From a popup, the new one replaces it over the same parent.
        """
        if isinstance(host, DocUIPopupWindow):
            parent = host.parent
            # Actions run on the parent come from the button that opened
            # the first popup in the chain.
            opener_widget_id = host.opener_widget_id
        else:
            assert isinstance(host, DocUIWindow)
            parent = host
            opener_widget_id = widgetid
        if parent is None:
            return

        # The popup's request carries no state of its own yet; the
        # parent's (with the action's sets applied) goes along as its
        # parent state.
        parent.pull_page_state_values()
        parent_state = copy.deepcopy(parent.page_state)
        if parent_state is not None and action.sets:
            parent_state.update(copy.deepcopy(action.sets))
        request = replace(action.request, state=None, parent_state=parent_state)

        popup = DocUIPopupWindow(
            self,
            request,
            parent=parent,
            action=action,
            origin_widget=widget,
            opener_widget_id=opener_widget_id,
        )
        parent.set_popup(popup)
        self._set_win_data(
            popup,
            _WinData(
                _WinState.FETCHING_FRESH_REQUEST,
                fetch_locale=bui.app.locale.current_locale,
            ),
        )
        popup.lock_ui()
        host_ref: weakref.ref[DocUIPageHost] = weakref.ref(popup)
        _bgrunner.submit(
            bui.CallStrict(
                self._process_request_in_bg,
                request,
                weakwin=host_ref,
                geometries=popup.page_geometries(),
                idprefix=popup.host_id_prefix,
                immediate=False,
                shown_time=time.monotonic(),
                timing=self._new_timing(request),
            )
        )

    def _close_popup(
        self,
        popup: DocUIPopupWindow,
        action: bacommon.docui.v2.Local,
        *,
        is_timed: bool,
    ) -> None:
        """Close a popup, then do whatever it says to its parent."""
        import bacommon.docui.v2 as dui2

        parent = popup.parent
        popup.dismiss()
        if parent is None:
            return

        if action.close_to is not None:
            bui.uilog.warning(
                'Ignoring doc-ui close_to %r in a popup; close the parent'
                ' back with a parent action instead.',
                action.close_to,
            )

        parent_type_id = (parent.page_state or {}).get('_t')

        # Values handed back go into the parent's state.
        if action.return_sets:
            values = dict(action.return_sets)
            if values.pop('_t', None) != parent_type_id:
                bui.uilog.warning(
                    'Ignoring doc-ui popup return values for state %r;'
                    ' the parent page has %r.',
                    action.return_sets.get('_t'),
                    parent_type_id,
                )
            elif values:
                parent.set_page_state_values(values)

        if action.parent_action is not None:
            if (
                action.parent_state_id is not None
                and action.parent_state_id != parent_type_id
            ):
                bui.uilog.warning(
                    'Ignoring doc-ui popup parent action for state %r;'
                    ' the parent page has %r.',
                    action.parent_state_id,
                    parent_type_id,
                )
                return
            parent_action = action.parent_action
            if not isinstance(
                parent_action, (dui2.Browse, dui2.Replace, dui2.Local)
            ) or (
                isinstance(parent_action, dui2.Local)
                and (
                    parent_action.parent_action is not None
                    or parent_action.refresh_parent
                )
            ):
                bui.uilog.warning(
                    'Ignoring doc-ui popup parent action of type %s.',
                    type(parent_action).__name__,
                )
                return
            # From the button that opened us, if it is still there (the
            # parent's page may have been rebuilt under us).
            opener = popup.opener_widget_id
            if opener is not None and bui.widget_by_id(opener) is None:
                opener = None
            self.run_action(parent, opener, parent_action, is_timed=is_timed)
            return

        if action.refresh_parent or action.return_sets:
            if parent.locked:
                # A request of its own is out and will bring a fresh
                # page (with any values we handed back in its state).
                bui.uilog.debug(
                    'Doc-ui popup parent busy; skipping its refresh.'
                )
                return
            self.replace(parent, parent.request, is_refresh=True)

    def _close_window(
        self, window: DocUIWindow, action: bacommon.docui.v2.Local
    ) -> None:
        """Close a window, back one step or to a page it names."""
        if action.parent_action is not None or action.refresh_parent:
            bui.uilog.warning(
                'Ignoring doc-ui popup parent action/refresh outside a'
                ' popup.'
            )
        if action.close_to is not None:
            target = self._find_close_to_target(window, action.close_to)
            if target is not None:
                if action.return_sets:
                    target.apply_return_sets(action.return_sets)
                window.main_window_back_to(target)
                return
            # Should not happen: the page means to return somewhere
            # we never came through, so the user lands somewhere
            # unintended. Say so loudly; the page needs fixing.
            bui.uilog.warning(
                'Doc-ui close_to target %r not found among the earlier'
                ' windows of %s (back stack: %s); closing just one'
                ' window instead.',
                action.close_to,
                type(self).__name__,
                self._describe_back_stack(window),
            )
        if action.return_sets:
            self._apply_return_sets(window, action.return_sets)
        window.main_window_back()

    def _find_close_to_target(
        self, window: DocUIWindow, path: str
    ) -> DocUIMainWindowState | None:
        """Find the nearest earlier window of ours showing a path.

        Only looks through consecutive windows of our own controller;
        never past them into anything else.
        """
        state = window.main_window_back_state
        while isinstance(
            state, DocUIMainWindowState
        ) and state.controller_type is type(self):
            if state.get_path() == path:
                return state
            state = state.parent
        return None

    def _describe_back_stack(self, window: DocUIWindow) -> str:
        """Our earlier windows' paths, nearest first (for warnings)."""
        paths: list[str] = []
        state = window.main_window_back_state
        while isinstance(
            state, DocUIMainWindowState
        ) and state.controller_type is type(self):
            paths.append(repr(state.get_path()))
            state = state.parent
        return ' <- '.join(paths) if paths else 'none'

    @staticmethod
    def _apply_return_sets(window: DocUIWindow, values: dict) -> None:
        """Hand values back to the doc-ui page a closing window returns to.

        They go into the request that page's window is recreated with,
        so it shows them and refreshes with them.
        """
        back_state = window.main_window_back_state
        if not isinstance(back_state, DocUIMainWindowState):
            bui.uilog.warning(
                'Ignoring doc-ui return values; not returning to a'
                ' doc-ui window.'
            )
            return
        back_state.apply_return_sets(values)

    def _run_immediate_effects_and_actions(
        self,
        *,
        client_effects: list[clfx.Effect],
        local_action: str | None,
        local_action_args: dict | None,
        widget: bui.Widget | None,
        window: DocUIPageHost,
        is_timed: bool,
        trigger: str | None = None,
    ) -> None:
        # We don't allow timed actions to trigger immediate
        # client-effects/local-actions. It would be too easy for such
        # things to get unintentionally re-triggered when navigating
        # back/etc. We only want those to happen due to direct button
        # presses or initial (non-refresh) responses, which should keep
        # things feeling mostly intentional.
        if is_timed:
            if client_effects:
                bui.uilog.warning(
                    'Ignoring client-effects (disallowed in timed actions).'
                )
            if local_action is not None:
                bui.uilog.warning(
                    'Ignoring local-action (disallowed in timed actions).'
                )
            return

        if bui.app.classic is not None and client_effects:
            # The window's targets let effects animate its page.
            bui.app.classic.run_bs_client_effects(
                client_effects, targets=window.anim_targets
            )
        if local_action is not None:
            self._run_local_action(
                window,
                local_action,
                {} if local_action_args is None else local_action_args,
                widget=widget,
                trigger=trigger,
            )

    def _run_local_action(
        self,
        host: DocUIPageHost,
        name: str,
        args: dict,
        *,
        widget: bui.Widget | None,
        trigger: str | None = None,
    ) -> None:
        """Run a local-action for a page in a window or popup."""
        window = host.host_main_window()
        if window is None:
            # A popup whose window has gone.
            bui.uilog.debug(
                'Dropping doc-ui local-action %s; its window is gone.', name
            )
            return
        try:
            self.local_action(
                DocUILocalAction(
                    name=name,
                    args=args,
                    widget=widget,
                    window=window,
                    trigger=trigger,
                    popup=(
                        host if isinstance(host, DocUIPopupWindow) else None
                    ),
                )
            )
        except Exception as exc:
            bui.uilog.exception('Error running local-action %s.', name)
            strip_exception_tracebacks(exc)

    def _get_win_data(self, window: DocUIPageHost) -> _WinData:
        val = getattr(window, '_wcdata')
        assert isinstance(val, _WinData)
        return val

    def _set_win_data(self, window: DocUIPageHost, data: _WinData) -> None:
        setattr(window, '_wcdata', data)

    def _process_request_in_bg(
        self,
        request: DocUIRequest,
        *,
        weakwin: weakref.ref[DocUIPageHost],
        geometries: PageGeometries,
        idprefix: str,
        immediate: bool,
        explicit_error: ErrorType | None = None,
        explicit_response: DocUIResponse | None = None,
        shown_time: float | None = None,
        timing: _timing.PageTiming | None = None,
    ) -> None:
        """Wrangle a request from within a background thread.

        This will always return a response, even on error conditions.

        ``shown_time`` (a ``time.monotonic()`` value) is when the window
        this request fills appeared; transitions are sped up for content
        that arrives soon after it (see _transition_scale()).

        ``timing`` follows the request through to the built page, so a
        page that was slow for local reasons can say where the time
        went (see the _timing module).
        """
        # pylint: disable=too-many-branches
        # pylint: disable=too-many-statements
        # pylint: disable=cyclic-import
        import bacommon.docui.v2 as dui2
        from bauiv1lib.docui import prep

        assert not bui.in_logic_thread()

        response: DocUIResponse | None = None
        error: DocUIController.ErrorType | None = None

        # The de-indexed copy prep renders from. Kept distinct from
        # `response`, which stays un-de-indexed so it can be cached and
        # re-prepped; see _resolve.deindex_response().
        prepresponse: dui2.Response | None = None

        if timing is None:
            timing = self._new_timing(request)
        t_start = time.monotonic()
        timing.queue = t_start - timing.submitted_at

        # Lets whatever fulfills or resolves this say it used the network.
        _timing.set_current(timing)

        if explicit_error is not None:
            error = explicit_error
        elif explicit_response is not None:
            response = explicit_response
        else:
            try:
                try:
                    response = self.fulfill_request(request)
                finally:
                    timing.fulfill = time.monotonic() - t_start
            except CleanError as exc:
                # The one exception case we officially handle. Translate
                # this to an error response with a custom message.
                response = self.error_response(request, custom_message=str(exc))
                strip_exception_tracebacks(exc)

            except Exception as exc:
                # fulfill_request is expected to gracefully return even
                # on errors. Make noise if it didn't.
                bui.uilog.exception(
                    'Error in fulfill_request().\n'
                    'It should always return responses; not throw exceptions.\n'
                    'Use error_response() when errors occur.',
                    exc_info=True,
                )
                strip_exception_tracebacks(exc)
                error = self.ErrorType.GENERIC

        # Validate any response we got.
        if response is not None:
            assert error is None
            responsetype = response.get_type_id()

            if responsetype is DocUIResponseTypeID.V1:
                # This client no longer works in v1 (servers serve v2
                # to any build with v2 support, so this implies either
                # a server bug or a v1-only mod controller).
                bui.uilog.error('Got v1 doc-ui response; this is unsupported.')
                error = self.ErrorType.GENERIC
                response = None

            elif responsetype is DocUIResponseTypeID.V2:
                assert isinstance(response, dui2.Response)
                error = self._v2_response_error(request, response)
                if error is not None:
                    response = None
                else:
                    try:
                        # Resolve referenced packages in our locale, then
                        # de-index a throwaway copy for prep to render
                        # from; the page then preps and renders natively.
                        from bauiv1lib.docui import _resolve

                        t_resolve = time.monotonic()
                        try:
                            _resolve.resolve_packages(response)
                        finally:
                            t_deindex = time.monotonic()
                            timing.resolve = t_deindex - t_resolve

                        # De-indexing rewrites the page in place, so it
                        # gets a copy and the wire response stays
                        # pristine. Everything the prep hands forward
                        # (button actions and their deferred effects)
                        # points into the copy.
                        prepresponse = copy.deepcopy(response)
                        _resolve.deindex_response(prepresponse)
                        timing.deindex = time.monotonic() - t_deindex
                    except Exception as exc:
                        bui.uilog.exception(
                            'Error resolving v2 doc-ui response.'
                        )
                        strip_exception_tracebacks(exc)
                        error = self.ErrorType.GENERIC
                        response = None
                        prepresponse = None
            elif responsetype is DocUIResponseTypeID.UNKNOWN:
                assert isinstance(response, UnknownDocUIResponse)
                bui.uilog.debug(
                    'Got unsupported docui response.', exc_info=True
                )
                error = self.ErrorType.NEED_UPDATE
                response = None
            else:
                # Make sure we cover all types we're aware of.
                assert_never(responsetype)

        if error is not None:
            response = self.error_response(request, error)
            # Locally authored, so it carries no package manifest and
            # has nothing to de-index; prep can render it directly.
            prepresponse = asserttype(response, dui2.Response)

        # Currently must be v2 if it made it to here.
        assert isinstance(response, dui2.Response)
        assert prepresponse is not None

        _timing.set_current(None)
        t_prep = time.monotonic()

        def _prep(
            src: dui2.Response,
        ) -> tuple[prep.PagePrep, PaneMode | None]:
            # The page lays out beside whatever viewer pane it gets (or
            # across the window if none); the window follows suit when
            # it shows the page (see DocUIWindow.instantiate_ui()).
            pane = geometries.pane_for_page(src.page)
            geometry = geometries.for_pane(pane)
            return (
                prep.prep_page(
                    src.page,
                    packages=list(src.packages),
                    geometry=geometry,
                    immediate=immediate,
                    transition_scale=_transition_scale(shown_time),
                    idprefix=idprefix,
                    description=timing.description,
                ),
                pane,
            )

        try:
            pageprep, pane = _prep(prepresponse)
        except Exception as exc:
            # A page we can't lay out (pages can come from untrusted
            # sources such as game hosts); show an error page rather
            # than leaving the window spinning forever.
            bui.uilog.exception('Error prepping doc-ui page.')
            strip_exception_tracebacks(exc)
            response = self.error_response(request)
            prepresponse = asserttype(response, dui2.Response)
            pageprep, pane = _prep(prepresponse)

        # Carry the de-indexed display-time effects along on the prep;
        # the response we hand to the ui thread is un-de-indexed, so
        # its own copies are not the runnable form.
        pageprep.client_effects = prepresponse.client_effects
        pageprep.pane = pane

        timing.handed_off_at = time.monotonic()
        timing.prep = timing.handed_off_at - t_prep

        # Go ahead and just push the response along with our weakref
        # back to the logic thread for handling. We could quick-out here
        # if the window is dead, but wrangling its refs here could
        # theoretically lead to it being deallocated here which could be
        # problematic.
        bui.pushcall(
            bui.CallStrict(
                self._handle_response_in_ui_thread,
                response,
                weakwin,
                pageprep,
                timing,
            ),
            from_other_thread=True,
        )

    def _handle_response_in_ui_thread(
        self,
        response: DocUIResponse,
        weakwin: weakref.ref[DocUIPageHost],
        pageprep: prep.PagePrep,
        timing: _timing.PageTiming | None = None,
    ) -> None:
        import bacommon.docui.v2 as dui2

        assert bui.in_logic_thread()

        t_start = time.monotonic()

        # If our target window died since we made the request (or a
        # popup has closed), no biggie.
        win = weakwin()
        if win is None or not win.host_alive():
            return

        # Currently should only be sending ourself v2 responses here.
        assert isinstance(response, dui2.Response)

        win.unlock_ui()

        # The request this response answers. Grab it before
        # set_last_response(): that adopts the page's declared state into
        # the window's request (so refreshes send it), and a request
        # carrying state is uncacheable -- which would keep any page
        # declaring state out of the cache entirely.
        answered_request = win.request

        win.set_last_response(
            response,
            response.status == dui2.ResponseStatus.SUCCESS,
            redisplay=(
                self._get_win_data(win).state
                is _WinState.REDISPLAYING_OLD_STATE
            ),
        )

        # Set the UI.
        try:
            win.instantiate_ui(pageprep)
        except Exception as exc:
            # A page we can't build (pages can come from untrusted
            # sources such as game hosts). Swap in an error page rather
            # than leaving a half-built one up; unless this already was
            # one, which would just loop.
            bui.uilog.exception('Error building doc-ui page.')
            strip_exception_tracebacks(exc)
            if self._get_win_data(win).state is _WinState.ERRORED:
                return
            self._set_win_data(win, _WinData(_WinState.ERRORED))
            win.lock_ui()
            _bgrunner.submit(
                bui.CallStrict(
                    self._process_request_in_bg,
                    win.request,
                    weakwin=weakref.ref(win),
                    geometries=win.page_geometries(),
                    idprefix=win.host_id_prefix,
                    immediate=True,
                    explicit_error=self.ErrorType.GENERIC,
                    timing=self._new_timing(win.request),
                )
            )
            return

        # The page is up; if that took long for reasons of our own
        # (nothing to do with the network), say where the time went.
        if timing is not None and timing.handed_off_at is not None:
            timing.hop = t_start - timing.handed_off_at
            timing.instantiate = time.monotonic() - t_start
            timing.report_if_slow()

        windata = self._get_win_data(win)
        state = windata.state

        # Remember fresh successful fetches so the next open of this
        # page is instant. Deliberately the un-de-indexed response --
        # prep rendered from its own copy, and keeping this one
        # un-de-indexed is what lets it be re-prepped later at whatever
        # ui-scale or window size it next appears at. Skipped if our
        # language changed while the request was out (see
        # _WinData.fetch_locale).
        if (
            (
                state is _WinState.FETCHING_FRESH_REQUEST
                or state is _WinState.REFRESHING
            )
            and response.status is dui2.ResponseStatus.SUCCESS
            and windata.fetch_locale is bui.app.locale.current_locale
        ):
            _cache.put(self, answered_request, response)

        # Run client-effects and local-actions ONLY after fresh requests
        # (don't want sounds and other actions firing when we navigate
        # back or resize a window).
        if state is _WinState.FETCHING_FRESH_REQUEST:
            if pageprep.client_effects and bui.app.classic is not None:
                bui.app.classic.run_bs_client_effects(
                    pageprep.client_effects, targets=win.anim_targets
                )
            if response.local_action is not None:
                self._run_local_action(
                    win,
                    response.local_action,
                    (
                        {}
                        if response.local_action_args is None
                        else response.local_action_args
                    ),
                    widget=None,
                )

        # Possibly take further action depending on state.
        if state is _WinState.REDISPLAYING_OLD_STATE:
            # Ok; we're done showing old state. For GET we can now kick off
            # a refresh to swap in the latest version of the page; for POST
            # this is as far as we go (don't want to repeat POST effects).
            # (win.request stays the original v1-or-v2 request here.)
            from bauiv1lib.docui import _resolve

            if _resolve.request_is_get(win.request):
                self.replace(win, win.request, is_refresh=True)
            else:
                self._set_idle_and_schedule_timed_action(response, weakwin)

        elif state is _WinState.ERRORED or state is _WinState.IDLE:
            pass
        elif (
            state is _WinState.FETCHING_FRESH_REQUEST
            or state is _WinState.REFRESHING
        ):
            self._set_idle_and_schedule_timed_action(response, weakwin)
        else:
            assert_never(state)

    def _set_idle_and_schedule_timed_action(
        self, response: DocUIResponse, weakwin: weakref.ref[DocUIPageHost]
    ) -> None:
        import bacommon.docui.v2 as dui2

        win = weakwin()
        assert win is not None
        assert self._get_win_data(win).state is not _WinState.IDLE
        assert isinstance(response, dui2.Response)

        refresh_timer: bui.AppTimer | None = None

        if response.timed_action is not None:

            # Limit delay to .25 seconds or more to prevent excessive
            # churn. Can revisit if there is a strong use case.
            refresh_timer = bui.AppTimer(
                max(0.250, response.timed_action_delay),
                bui.WeakCallStrict(
                    self._run_timed_action,
                    weakwin,
                    response.timed_action,
                ),
            )
        self._set_win_data(win, _WinData(_WinState.IDLE, refresh_timer))

    def _run_timed_action(
        self,
        weakwin: weakref.ref[DocUIPageHost],
        action: bacommon.docui.v2.Action,
    ) -> None:
        # If our target window died since we set this timer, no biggie.
        win = weakwin()
        if win is None:
            return

        state = self._get_win_data(win).state
        if state is not _WinState.IDLE:
            bui.uilog.warning(
                'win has non-idle state in _run_timed_action; not expected'
            )
            return
        self.run_action(win, widgetid=None, action=action, is_timed=True)
