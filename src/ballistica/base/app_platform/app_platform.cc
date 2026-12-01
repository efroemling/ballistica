// Released under the MIT License. See LICENSE for details.

#include "ballistica/base/app_platform/app_platform.h"

#include <csignal>
#include <cstdio>
#include <list>
#include <string>

#include "ballistica/core/logging/logging.h"
#include "ballistica/shared/buildconfig/buildconfig_common.h"

#if !BA_PLATFORM_WINDOWS
#include <fcntl.h>
#include <poll.h>
#endif

#include <Python.h>

#include "ballistica/base/app_adapter/app_adapter.h"
#include "ballistica/base/base.h"
#include "ballistica/base/discord/discord.h"
#include "ballistica/base/input/input.h"
#include "ballistica/base/logic/logic.h"
#include "ballistica/base/python/base_python.h"
#include "ballistica/core/core.h"
#include "ballistica/core/platform/platform.h"
#include "ballistica/shared/foundation/event_loop.h"
#include "ballistica/shared/python/python.h"

namespace ballistica::base {

AppPlatform::AppPlatform() = default;

void AppPlatform::PostInit() {
  // Make sure any overrides remember to call us.
  ran_base_post_init_ = true;
}

AppPlatform::~AppPlatform() = default;

void AppPlatform::LoginAdapterGetSignInToken(const std::string& login_type,
                                             int attempt_id) {
  // Default implementation simply calls completion callback immediately.
  // Platform subclasses (Apple Game Center, Android GPGS) override for
  // their own adapters. Discord has its own non-adapter flow via
  // discord_request_sign_in_token.
  g_base->logic->event_loop()->PushCall([login_type, attempt_id] {
    PythonRef args(Py_BuildValue("(sss)", login_type.c_str(),
                                 std::to_string(attempt_id).c_str(), ""),
                   PythonRef::kSteal);
    g_base->python->objs()
        .Get(BasePython::ObjID::kLoginAdapterGetSignInTokenResponseCall)
        .Call(args);
  });
}

void AppPlatform::LoginAdapterBackEndActiveChange(const std::string& login_type,
                                                  bool active) {
  // Default is no-op.
}

auto AppPlatform::GetPublicDeviceUUID() -> std::string {
  assert(g_core);

  if (public_device_uuid_.empty()) {
    std::list<std::string> inputs{g_core->platform->GetDeviceUUIDInputs()};

    // This UUID is supposed to change periodically, so let's plug in
    // some stuff to enforce that.
    inputs.emplace_back(g_core->platform->GetOSVersionString());

    // This part gets shuffled periodically by my version-increment tools.
    // We used to plug version in directly here, but that caused uuids to
    // shuffle too rapidly during periods of rapid development. This
    // keeps it more constant.
    // __last_rand_uuid_component_shuffle_date__ 2026 12 1
    auto rand_uuid_component{"9QKH91Z2BFWJQVC6YFBI7VEIH65I3282"};

    inputs.emplace_back(rand_uuid_component);
    auto gil{Python::ScopedInterpreterLock()};
    auto pylist{Python::StringList(inputs)};
    auto args{Python::SingleMemberTuple(pylist)};
    auto result = g_base->python->objs()
                      .Get(base::BasePython::ObjID::kHashStringsCall)
                      .Call(args);
    assert(result.UnicodeCheck());
    public_device_uuid_ = result.Str();
  }
  return public_device_uuid_;
}

void AppPlatform::Purchase(const std::string& item) {
  // We use alternate _c ids for consumables in some cases where
  // we originally used entitlements. We are all consumables now though
  // so we can purchase for different accounts.
  std::string item_filtered{item};
  if (g_buildconfig.variant_amazon_appstore()) {
    if (item == "bundle_bones" || item == "bundle_bernard"
        || item == "bundle_frosty" || item == "bundle_santa" || item == "pro"
        || item == "pro_sale") {
      item_filtered = item + "_c";
    }
  }
  DoPurchase(item_filtered);
}

void AppPlatform::DoPurchase(const std::string& item) {
  // Just print 'unavailable' by default.
  g_base->python->objs().PushCall(
      base::BasePython::ObjID::kUnavailableMessageCall);
}

void AppPlatform::RestorePurchases() {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "RestorePurchases() unimplemented");
}

void AppPlatform::PurchaseAck(const std::string& purchase,
                              const std::string& order_id) {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "PurchaseAck() unimplemented");
}

void AppPlatform::OpenURL(const std::string& url) {
  // We can be called from any thread, but DoOpenURL expects to be run in
  // the main thread.
  g_base->app_adapter->PushMainThreadCall(
      [url] { g_base->platform->DoOpenURL(url); });
}

void AppPlatform::DoOpenURL(const std::string& url) {
  // As a default, use Python's webbrowser module functionality.
  // It expects to be run in the logic thread though so we need
  // to push it over that way.
  g_base->logic->event_loop()->PushCall(
      [url] { g_base->python->OpenURLWithWebBrowserModule(url); });
}

auto AppPlatform::OverlayWebBrowserIsSupported() -> bool { return false; }

void AppPlatform::OverlayWebBrowserOpenURL(const std::string& url) {
  BA_PRECONDITION(OverlayWebBrowserIsSupported());

  std::scoped_lock lock(web_overlay_mutex_);
  if (web_overlay_open_) {
    g_core->logging->Log(
        LogName::kBa, LogLevel::kError,
        "OverlayWebBrowserOnClose called with already existing overlay.");
    return;
  }
  web_overlay_open_ = true;

  // We can be called from any thread, but DoOpenURL expects to be called
  // from the main thread.
  g_base->app_adapter->PushMainThreadCall(
      [url] { g_base->platform->DoOverlayWebBrowserOpenURL(url); });
}

auto AppPlatform::OverlayWebBrowserIsOpen() -> bool {
  BA_PRECONDITION(OverlayWebBrowserIsSupported());
  // No reason to lock the mutex here I think.
  return web_overlay_open_;
}

void AppPlatform::OverlayWebBrowserOnClose() {
  std::scoped_lock lock(web_overlay_mutex_);
  if (!web_overlay_open_) {
    g_core->logging->Log(
        LogName::kBa, LogLevel::kError,
        "OverlayWebBrowserOnClose called with no known overlay.");
  }
  web_overlay_open_ = false;
}

void AppPlatform::OverlayWebBrowserClose() {
  BA_PRECONDITION(OverlayWebBrowserIsSupported());

  // I don't think theres any point to looking at the opened-state, is
  // there? This call needs to gracefully handle any state.

  // We can be called from any thread, but DoOverlayWebBrowserClose expects
  // to be called from the main thread.
  g_base->app_adapter->PushMainThreadCall(
      [] { g_base->platform->DoOverlayWebBrowserClose(); });
}

void AppPlatform::DoOverlayWebBrowserOpenURL(const std::string& url) {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "DoOpenURLInOverlayBrowser unimplemented");
}

void AppPlatform::DoOverlayWebBrowserClose() {
  // As a default, use Python's webbrowser module functionality.
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "DoOverlayWebBrowserClose unimplemented");
}

#if !BA_PLATFORM_WINDOWS
static void HandleSIGINT(int s) {
  // For safety, do nothing but set a simple flag here.
  g_event_loop_got_sigint = 1;
}
static void HandleSIGTERM(int s) {
  // For safety, do nothing but set a simple flag here.
  g_event_loop_got_sigterm = 1;
}
#endif

void AppPlatform::SetupInterruptHandling() {
// This default implementation covers non-windows platforms.
#if BA_PLATFORM_WINDOWS
  throw Exception();
#else
  {
    struct sigaction handler{};
    handler.sa_handler = HandleSIGINT;
    sigemptyset(&handler.sa_mask);
    handler.sa_flags = 0;
    sigaction(SIGINT, &handler, nullptr);
  }
  {
    struct sigaction handler{};
    handler.sa_handler = HandleSIGTERM;
    sigemptyset(&handler.sa_mask);
    handler.sa_flags = 0;
    sigaction(SIGTERM, &handler, nullptr);
  }
#endif
}

void AppPlatform::OnAppStart() { assert(g_base->InLogicThread()); }
void AppPlatform::OnAppSuspend() { assert(g_base->InLogicThread()); }
void AppPlatform::OnAppUnsuspend() { assert(g_base->InLogicThread()); }
void AppPlatform::OnAppShutdown() { assert(g_base->InLogicThread()); }
void AppPlatform::OnAppShutdownComplete() { assert(g_base->InLogicThread()); }
void AppPlatform::OnScreenSizeChange() { assert(g_base->InLogicThread()); }
void AppPlatform::ApplyAppConfig() { assert(g_base->InLogicThread()); }

auto AppPlatform::HaveStringEditor() -> bool { return false; }

void AppPlatform::InvokeStringEditor(PyObject* string_edit_adapter) {
  BA_PRECONDITION(HaveStringEditor());
  BA_PRECONDITION(g_base->InLogicThread());

  // We assume there's a single one of these at a time. Hold on to it.
  string_edit_adapter_.Acquire(string_edit_adapter);

  // An OS editor is about to take over input, so whatever press opened
  // it will never deliver its release to us (and on some platforms we
  // stop being fed events entirely while it is up). Drop held states now
  // so nothing stays stuck down behind the editor -- same reason the dev
  // console does this when it opens.
  g_base->input->ResetHoldStates();

  // Pull values from Python and ship them along to our platform
  // implementation.
  auto desc = string_edit_adapter_.GetAttr("description").ValueAsString();
  auto initial_text =
      string_edit_adapter_.GetAttr("initial_text").ValueAsString();
  auto max_length =
      string_edit_adapter_.GetAttr("max_length").ValueAsOptionalInt();
  auto is_password = string_edit_adapter_.GetAttr("is_password").ValueAsBool();
  // Kind is a babase.StringEditKind enum; ship its str value.
  auto kind =
      string_edit_adapter_.GetAttr("kind").GetAttr("value").ValueAsString();
  // TODO(ericf): pass along screen_space_center if its ever useful.

  g_base->platform->DoInvokeStringEditor(desc, initial_text, max_length,
                                         is_password, kind);
}

/// Should be called by platform StringEditor to apply a value.
void AppPlatform::StringEditorApply(const std::string& val, bool submit) {
  BA_PRECONDITION(HaveStringEditor());
  BA_PRECONDITION(g_base->InLogicThread());
  BA_PRECONDITION(string_edit_adapter_.exists());
  auto args = PythonRef::Stolen(
      Py_BuildValue("(sO)", val.c_str(), submit ? Py_True : Py_False));
  string_edit_adapter_.GetAttr("apply").Call(args);
  string_edit_adapter_.Release();
}

/// Should be called by platform StringEditor to signify a cancel.
void AppPlatform::StringEditorCancel() {
  BA_PRECONDITION(HaveStringEditor());
  BA_PRECONDITION(g_base->InLogicThread());
  BA_PRECONDITION(string_edit_adapter_.exists());
  string_edit_adapter_.GetAttr("cancel").Call();
  string_edit_adapter_.Release();
}

void AppPlatform::DoInvokeStringEditor(const std::string& title,
                                       const std::string& value,
                                       std::optional<int> max_chars,
                                       bool is_password,
                                       const std::string& kind) {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "FIXME: DoInvokeStringEditor() unimplemented");
}

auto AppPlatform::HasGyro() -> bool {
  if (!have_gyro_value_) {
    have_gyro_ = DoHasGyro();
    have_gyro_value_ = true;
  }
  return have_gyro_;
}

auto AppPlatform::DoHasGyro() -> bool { return false; }

auto AppPlatform::SupportsOpenDirExternally() -> bool { return false; }

void AppPlatform::OpenDirExternally(const std::string& path) {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "OpenDirExternally() unimplemented");
}

auto AppPlatform::AdPrivacyOptionsRequired() -> bool { return false; }

void AppPlatform::ShowAdPrivacyOptions() {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "ShowAdPrivacyOptions() unimplemented");
}

void AppPlatform::OpenFileExternally(const std::string& path) {
  g_core->logging->Log(LogName::kBa, LogLevel::kError,
                       "OpenFileExternally() unimplemented");
}

auto AppPlatform::SafeStdinFGetS(char* s, int n, FILE* iop) -> char* {
#if BA_PLATFORM_WINDOWS
  // Use plain old vanilla fgets on Windows since blocking stdin reads
  // don't seem to prevent the app from exiting there.
  return fgets(s, n, iop);

#else

  // On unixy platforms, plug in a vanilla fgets() implementation (see
  // https://stackoverflow.com/questions/16397832/fgets-implementation-kr)
  // but replace the getc() with a custom version of our own that uses
  // poll() to periodically check if we should bail while waiting for input.
  int c{};
  char* cs{};
  cs = s;

  while (--n > 0 && (c = SmartGetC_(iop)) != EOF) {
    if ((*cs++ = c) == '\n') {
      break;
    }
  }

  *cs = '\0';
  return (c == EOF && cs == s) ? NULL : s;
#endif  // BA_PLATFORM_WINDOWS
}

int AppPlatform::SmartGetC_(FILE* stream) {
#if BA_PLATFORM_WINDOWS
  return -1;
#else
  // Refill our buffer if needed.
  while (stdin_buffer_.empty()) {
    struct pollfd fds[1];

    // Initialize the pollfd structure for stdin
    fds[0].fd = STDIN_FILENO;
    fds[0].events = POLLIN;

    // Let's break approximately 4 times per second to see if we should
    // bail.
    int ret = poll(fds, 1, 287);

    if (ret == 0) {
      // Poll timed out. Check whether we should bail and then do it again.

      // If the app is working on gracefully shutting down OR the engine has
      // died (from a fatal error or whatever else), fake an EOF.
      if (g_base->logic->shutting_down() || g_core->engine_done()) {
        return EOF;
      }

      continue;
    }
    if (ret == -1) {
      // Error in poll
      perror("poll");
      return EOF;
    }

    // Need to catch these error cases and bail, oherwise we'll spin
    // forever getting the same thing. (Noticed this happening on Mac build
    // where we get an immediate POLLNVAL if there's no terminal attached
    // to stdin.
    if (fds[0].revents & (POLLERR | POLLNVAL | POLLHUP)) {
      return EOF;
    }

    if (fds[0].revents & POLLIN) {
      // stdin is ready for reading.
      char buffer[256];

      // Read characters from stdin
      ssize_t bytes_read = read(STDIN_FILENO, buffer, sizeof(buffer));

      if (bytes_read == -1) {
        // Error reading from stdin
        perror("read");
        return EOF;
      }

      for (int i = 0; i < bytes_read; ++i) {
        stdin_buffer_.push_back(buffer[i]);
      }
    }
  }
  auto out = stdin_buffer_.front();
  stdin_buffer_.pop_front();
  return out;
#endif  // BA_PLATFORM_WINDOWS
}

}  // namespace ballistica::base
