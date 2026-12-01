# Released under the MIT License. See LICENSE for details.
#
"""Typed Java<->C++ Android message specs.

Consumed by codegen via the ``gen_android_message_java`` and
``gen_android_message_cpp`` pcommands. Adding a new message here
and running ``make codegen`` regenerates bindings + abstract handler
base classes on both sides; any side that fails to implement the
new handler method is a compile error.

Not imported at runtime on either side — this is build-time only.

Type definitions (``Dir``, ``Field``, ``Message``, token constants)
live in ``tools/batools/android_messages.py`` rather than here so
that spinoff projects which omit the ``base`` featureset still
type-check the codegen module cleanly, and so this spec module
is self-typecheckable in spinoff projects (public bombsquad,
etc.) which don't have ``tools/batoolsinternal/``. See
``docs/design/spinoff.md`` for the rationale.
"""

from batools.android_messages import (
    BOOL,
    Dir,
    Field,
    FLOAT,
    INT,
    Message,
    STR,
    STR_LIST,
)

MESSAGES: list[Message] = [
    # ---- Java -> Native ----
    Message(
        name='BackPress',
        direction=Dir.JAVA_TO_NATIVE,
        doc='User pressed the Android back button.',
    ),
    Message(
        name='MainThreadCall',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('call_id', INT)],
        doc='Run a previously-registered call by id on the C++ main thread.',
    ),
    Message(
        name='ScreenMessage',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('text', STR),
            Field('r', FLOAT),
            Field('g', FLOAT),
            Field('b', FLOAT),
        ],
        doc='Display a colored screen message via the engine.',
    ),
    Message(
        name='InputDeviceEvent',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('m_type', INT),
            Field('joy_id', INT),
            Field('i_val', INT),
            Field('f_val', FLOAT),
            Field('s_val', STR),
        ],
        doc='Keyboard/joystick lifecycle and button events from Android.',
    ),
    Message(
        name='KeyDownEvent',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('keycode', INT)],
        doc='Hardware key down event (Android keycode).',
    ),
    Message(
        name='KeyUpEvent',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('keycode', INT)],
        doc='Hardware key up event (Android keycode).',
    ),
    Message(
        name='NetAvailChanged',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('available', BOOL)],
        doc='ConnectivityManager network availability changed.',
    ),
    Message(
        name='OSMusicPlayingChanged',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('playing', BOOL)],
        doc=(
            'Whether another app is playing music (a started USAGE_MEDIA'
            ' player in the AudioPlaybackCallback list); game music'
            ' yields to it. Sent on change and re-seeded on every onStart.'
        ),
    ),
    Message(
        name='DisplayInsetsChanged',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('left', FLOAT),
            Field('right', FLOAT),
            Field('bottom', FLOAT),
            Field('top', FLOAT),
        ],
        doc=(
            'Display-cutout safe insets changed, as fractions (0-1) of'
            ' the window in each direction. Fractions rather than'
            ' pixels because the GL surface is often a scaled-down'
            ' version of the window; sending pixels invites applying'
            ' window-space values in surface space. Sent on rotation'
            ' and any other insets update.'
        ),
    ),
    Message(
        name='SetRunning',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('running', BOOL)],
        doc='Java lifecycle pause/resume signal (engine suspend/unsuspend).',
    ),
    Message(
        name='SetActive',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('active', BOOL)],
        doc='Java app foreground/background activity signal.',
    ),
    Message(
        name='GyroEvent',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('x', FLOAT),
            Field('y', FLOAT),
            Field('z', FLOAT),
        ],
        doc='Gyroscope sensor reading (orientation-corrected by Java).',
    ),
    Message(
        name='ResetAppState',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Reset the engine to the main menu (if bootstrap is complete).',
    ),
    Message(
        name='StringEditorCancel',
        direction=Dir.JAVA_TO_NATIVE,
        doc='User dismissed the in-game string editor dialog.',
    ),
    Message(
        name='StringEditorApply',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('value', STR),
            Field('submit', BOOL),
        ],
        doc=(
            'User accepted edits in the in-game string editor dialog. '
            'Submit means the commit came from an enter-equivalent '
            'gesture (keyboard action key, send button) and should '
            'also trigger the target\'s return-press action, matching '
            'desktop inline editing; non-submit applies (tap-outside) '
            'just store the value.'
        ),
    ),
    Message(
        name='AwardAdTickets',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Award the user tickets for watching an ad.',
    ),
    Message(
        name='AwardAdTournamentEntry',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Award the user a tournament entry for watching an ad.',
    ),
    Message(
        name='AdViewComplete',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('network', STR),
            Field('actually_watched', BOOL),
        ],
        doc='Ad view finished; report network and whether it actually played.',
    ),
    Message(
        name='AdPrivacyOptionsRequired',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('required', BOOL)],
        doc=(
            'Whether the ad consent SDK (Google UMP) says users must be'
            ' able to revisit their ad privacy choices (true in regions'
            ' with consent rules, e.g. the EEA). Sent after every consent'
            ' info update; drives the Advanced settings privacy row.'
        ),
    ),
    Message(
        name='DisplayUrlString',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('url', STR)],
        doc='Java passes a URL to native for in-game display.',
    ),
    Message(
        name='MusicPlayFailed',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('filename', STR)],
        doc='MediaPlayer failed to play a track; show the user an error.',
    ),
    Message(
        name='MemoryWarning',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('level', STR)],
        doc='Android low-memory callback; level is LOW/MEDIUM/HIGH.',
    ),
    Message(
        name='SetLaunchVls',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('value', STR)],
        doc='Launch verification load store payload (used for root detection).',
    ),
    Message(
        name='VScroll',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('amount', FLOAT)],
        doc='Vertical mouse-wheel scroll event.',
    ),
    Message(
        name='HScroll',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('amount', FLOAT)],
        doc='Horizontal mouse-wheel scroll event.',
    ),
    Message(
        name='SetNativeRes',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('width', INT),
            Field('height', INT),
        ],
        doc='Reported native resolution from the Android surface.',
    ),
    Message(
        name='Log',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('level', STR),
            Field('message', STR),
        ],
        doc='Java log event for routing through the engine log pipeline.',
    ),
    # ---- Java -> Native (flavor-specific senders) ----
    Message(
        name='NotLoggedInError',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "not signed in" screen message.',
    ),
    Message(
        name='TemporarilyUnavailableMessage',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "temporarily unavailable" message.',
    ),
    Message(
        name='ThermalFrameRateCapNotice',
        direction=Dir.JAVA_TO_NATIVE,
        doc=(
            'Show the "device is running hot; frame rate reduced" screen'
            ' message. Sent once per run when the thermal frame-rate'
            ' back-off engages on a display faster than 60hz.'
        ),
    ),
    Message(
        name='InProgressMessage',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "in progress" message.',
    ),
    Message(
        name='ErrorMessage',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the generic error screen message.',
    ),
    Message(
        name='PurchaseNotValidError',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "purchase not valid" error message.',
    ),
    Message(
        name='PurchaseAlreadyInProgressError',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "purchase already in progress" error message.',
    ),
    Message(
        name='PurchasePendingNotice',
        direction=Dir.JAVA_TO_NATIVE,
        doc=(
            'Show the "payment pending" dialog. Sent when a purchase flow'
            ' the user just initiated comes back PENDING (UPI, cash, some'
            ' bank methods): nothing is granted until the order clears,'
            ' so without this the flow just silently closes.'
        ),
    ),
    Message(
        name='CardboardRingPull',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Cardboard VR ring pull (orientation reset).',
    ),
    Message(
        name='GooglePlayPurchasesNotAvailableMessage',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "Google Play purchases not available" message.',
    ),
    Message(
        name='GooglePlayServicesNotAvailableMessage',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Show the "Google Play services not available" message.',
    ),
    Message(
        name='KeepAudioWhenInactiveHint',
        direction=Dir.JAVA_TO_NATIVE,
        doc='Hint the engine to keep audio running while inactive.',
    ),
    Message(
        name='AchievementList',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('achievements', STR_LIST)],
        doc='Unlocked-achievement IDs reported by the Java side.',
    ),
    Message(
        name='SubmitAnalyticsCountsResponse',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('json', STR)],
        doc='Java side returns submit-analytics-counts payload.',
    ),
    Message(
        name='DeepLink',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('url', STR)],
        doc='Java passes a deep-link URL to the engine.',
    ),
    Message(
        name='HaveIncentivizedAd',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('available', BOOL)],
        doc='Set whether an incentivized ad is available to show.',
    ),
    Message(
        name='SetLastAdNetwork',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('network', STR)],
        doc='Record the most recent ad network name.',
    ),
    Message(
        name='ProductPrice',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('product_id', STR),
            Field('price', STR),
        ],
        doc='Update the displayed price for an in-app product.',
    ),
    Message(
        name='SetAccountToken',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('token_type', STR),
            Field('token_value', STR),
        ],
        doc='Java provides an updated v1 account token.',
    ),
    Message(
        name='PurchaseTransaction',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('item', STR),
            Field('receipt', STR),
            Field('signature', STR),
            Field('order_id', STR),
            Field('user_initiated', BOOL),
        ],
        doc='A purchase transaction completed (or failed) on the Java side.',
    ),
    Message(
        name='LoginAdapterGetSignInTokenResponse',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('login_type', STR),
            Field('attempt_id', STR),
            Field('result', STR),
        ],
        doc='Java responds to a login-adapter sign-in token request.',
    ),
    Message(
        name='ImplicitSignIn',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('login_type', STR),
            Field('login_id', STR),
            Field('name', STR),
        ],
        doc='Java reports an implicit (auto) sign-in.',
    ),
    Message(
        name='ImplicitLogout',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('login_type', STR)],
        doc='Java reports an implicit sign-out.',
    ),
    Message(
        name='DeviceHapticsSupported',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('supported', BOOL)],
        doc=(
            'Whether the device itself can play our haptic effects: it'
            ' has a vibrator and the OS is new enough for predefined'
            ' effects (API 29+). Sent once when native init completes.'
        ),
    ),
    Message(
        name='LocalNetworkPermissionState',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[Field('granted', BOOL), Field('can_request', BOOL)],
        doc=(
            "State of Android 17's ACCESS_LOCAL_NETWORK runtime"
            ' permission (always granted below API 37). can_request is'
            ' false once the user has denied it for good, when a'
            ' request no longer shows a dialog and Settings is the'
            ' only way to grant it. Sent when native init completes,'
            ' on every resume, and after each request.'
        ),
    ),
    Message(
        name='NearbyServiceEvent',
        direction=Dir.JAVA_TO_NATIVE,
        fields=[
            Field('added', BOOL),
            Field('service_type', STR),
            Field('instance', STR),
            Field('name', STR),
            Field('address', STR),
            Field('port', INT),
            Field('txt_keys', STR_LIST),
            Field('txt_values', STR_LIST),
        ],
        doc=(
            'A DNS-SD browse result from NsdManager (see NearbyBrowse):'
            ' added=true reports an address for a service instance,'
            ' false that the instance went away. instance identifies it'
            ' across both. txt_keys/txt_values are its TXT record.'
        ),
    ),
    # ---- Native -> Java ----
    Message(
        name='RunMainThreadCall',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('call_id', INT)],
        doc=(
            'Ask Java to schedule a main-thread call by id; the Java side '
            'sends MainThreadCall back to dispatch it on the C++ main thread.'
        ),
    ),
    Message(
        name='OpenDirExternally',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('path', STR)],
        doc=(
            'Show a directory in the system file browser. Only dirs inside'
            ' the mods dir can be shown (via ModsDocumentsProvider); for'
            ' anything else, or if no browser handles it, the Java side'
            ' sends back a ScreenMessage with the path instead.'
        ),
    ),
    Message(
        name='MusicPlay',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('filename', STR)],
        doc='Begin playback of the named music asset.',
    ),
    Message(
        name='MusicPlayMultiple',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('filenames', STR_LIST)],
        doc='Begin playback of an ordered list of music asset filenames.',
    ),
    Message(
        name='MusicStop',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Stop the music player (preserving its prepared state).',
    ),
    Message(
        name='MusicShutdown',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Tear down the music player entirely.',
    ),
    Message(
        name='MusicSetVolume',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('volume', FLOAT)],
        doc='Set music player volume in [0, 1].',
    ),
    Message(
        name='SignIn',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Ask the Java side to start the v1 sign-in flow.',
    ),
    Message(
        name='SignOut',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Ask the Java side to sign out of the v1 account.',
    ),
    Message(
        name='SubmitAnalyticsCounts',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Submit accumulated analytics counts.',
    ),
    Message(
        name='RequestStoragePermission',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Request runtime WRITE_EXTERNAL_STORAGE permission.',
    ),
    Message(
        name='CrashlyticsNonFatalError',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Report a non-fatal error to Crashlytics (if hooked up).',
    ),
    Message(
        name='InvokeStringEditor',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('title', STR),
            Field('value', STR),
            Field('max_chars', INT),
            Field('is_password', BOOL),
            Field('kind', STR),
        ],
        doc=(
            'Pop up the OS string-edit dialog. A max_chars of -1 means '
            'unlimited. Kind is a babase.StringEditKind value and drives '
            'presentation (keyboard action, title/button visibility). '
            'The Java side replies with StringEditorApply or '
            'StringEditorCancel.'
        ),
    ),
    Message(
        name='V1LoginDidChange',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('login_id', STR)],
        doc='V1 login state changed; empty login_id means signed out.',
    ),
    Message(
        name='SetRes',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('resolution', STR)],
        doc='Java sets render resolution from a "WIDTHxHEIGHT" string.',
    ),
    Message(
        name='SetAnalyticsScreen',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('screen', STR)],
        doc='Set the current analytics screen name.',
    ),
    Message(
        name='AndroidMiscReadVals',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('json', STR)],
        doc='Set the Java miscellaneous-read-values JSON blob.',
    ),
    Message(
        name='ShowAd',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('purpose', STR)],
        doc='Show an ad with the given purpose tag.',
    ),
    Message(
        name='ShowAdPrivacyOptions',
        direction=Dir.NATIVE_TO_JAVA,
        doc=(
            "Show the ad consent SDK's privacy options form, where users"
            ' can change their ad consent choices.'
        ),
    ),
    Message(
        name='FatalErrorMessage',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('message', STR)],
        doc='Show a fatal error message to the user.',
    ),
    Message(
        name='IncrementAnalyticsCount',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('name', STR),
            Field('increment', INT),
        ],
        doc='Bump a Java-side analytics counter by `increment`.',
    ),
    Message(
        name='IncrementAnalyticsCountRaw',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('name', STR),
            Field('increment', INT),
        ],
        doc='Raw Google Play Player Analytics counter increment.',
    ),
    Message(
        name='IncrementAnalyticsCountRaw2',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('name', STR),
            Field('uses_increment', BOOL),
            Field('increment', INT),
        ],
        doc='Raw Google Play Player Analytics counter increment (2-arg form).',
    ),
    Message(
        name='SetGameLoading',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('loading', BOOL)],
        doc=(
            'Tell the OS whether the game is in a loading phase, via '
            "Android's GameState API (API 33+). The Java side also flips "
            'this on by itself when it kicks off native-layer init; the '
            'engine sends false when the construct-mode asset gate opens '
            '(bring-up complete). Devices whose Power HAL wires the '
            'GAME_LOADING power mode can boost clocks for the duration.'
        ),
    ),
    Message(
        name='RequestLocalNetworkPermission',
        direction=Dir.NATIVE_TO_JAVA,
        doc=(
            "Request Android 17's ACCESS_LOCAL_NETWORK permission. Java"
            ' sends LocalNetworkPermissionState back with the outcome.'
        ),
    ),
    Message(
        name='SetLocalNetworkListening',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('listening', BOOL)],
        doc=(
            "Whether the engine's local-network listener (classic"
            ' networking / the remote-app server) is up: true while an'
            ' app-mode wants it and the app is not suspended. Java holds'
            ' a wifi multicast lock while true; many devices (Pixels'
            ' among them) drop inbound broadcast without one, which'
            ' hides us from LAN scans.'
        ),
    ),
    Message(
        name='NearbyAdvertise',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('service_type', STR),
            Field('port', INT),
            Field('name', STR),
            Field('txt_keys', STR_LIST),
            Field('txt_values', STR_LIST),
        ],
        doc=(
            'Advertise our game socket as a DNS-SD service via'
            ' NsdManager (replacing any earlier registration of that'
            ' type); port 0 stops advertising the type.'
        ),
    ),
    Message(
        name='NearbyBrowse',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('service_types', STR_LIST)],
        doc=(
            'Browse for these DNS-SD service types via NsdManager,'
            ' replacing any earlier browse (empty stops browsing).'
            ' Results come back as NearbyServiceEvent.'
        ),
    ),
    Message(
        name='SetThermalThrottling',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('enabled', BOOL)],
        doc=(
            'Whether we drop our frame rate under severe thermal pressure'
            " (the 'Thermal Throttling' graphics setting). Sent each time"
            ' graphics settings are applied; while off, Java tracks'
            ' thermal state but neither caps the rate nor shows the'
            ' notice.'
        ),
    ),
    Message(
        name='DeviceHaptic',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('effect', INT)],
        doc=(
            'Play a predefined haptic effect on the device itself (not a'
            ' controller). The value is an Android'
            ' VibrationEffect.EFFECT_* id; which effect an event gets is'
            ' decided on the native side. Ignored where'
            ' DeviceHapticsSupported reported false.'
        ),
    ),
    # ---- Native -> Java (flavor-specific actions) ----
    Message(
        name='ShowLeaderboards',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Show the Play Games leaderboards UI (Google flavor).',
    ),
    Message(
        name='ShowAchievements',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Show the Play Games achievements UI (Google flavor).',
    ),
    Message(
        name='ShowGameService',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Show the Play Games game-service UI (Google flavor).',
    ),
    Message(
        name='ShowLeaderboard',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('leaderboard_id', STR)],
        doc='Show a specific Play Games leaderboard (Google flavor).',
    ),
    Message(
        name='SubmitAchievement',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('achievement_id', STR)],
        doc='Submit a Play Games achievement unlock (Google flavor).',
    ),
    Message(
        name='SubmitScore',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('leaderboard_id', STR),
            Field('score', INT),
        ],
        doc='Submit a score to a Play Games leaderboard (Google flavor).',
    ),
    Message(
        name='MoveTaskToBack',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Ask Android to background our activity (back-quit path).',
    ),
    Message(
        name='ReviewRequest',
        direction=Dir.NATIVE_TO_JAVA,
        doc='Ask the Java side to prompt for an in-app review.',
    ),
    Message(
        name='Purchase',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('item', STR)],
        doc='Begin an in-app purchase flow for an item id.',
    ),
    Message(
        name='PurchaseAck',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('purchase', STR),
            Field('order_id', STR),
        ],
        doc='Acknowledge a successful purchase to the Java IAP layer.',
    ),
    Message(
        name='SetGvrRenderTargetScale',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[Field('scale', FLOAT)],
        doc='Set Google VR render-target scale (Cardboard flavor).',
    ),
    Message(
        name='LoginAdapterGetSignInToken',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('login_type', STR),
            Field('attempt_id', INT),
        ],
        doc='Ask the Java side for a sign-in token for a login adapter.',
    ),
    Message(
        name='LoginAdapterBackEndActiveChange',
        direction=Dir.NATIVE_TO_JAVA,
        fields=[
            Field('login_type', STR),
            Field('active', BOOL),
        ],
        doc='Notify Java that a login adapter back-end active state changed.',
    ),
]
