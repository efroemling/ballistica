// Released under the MIT License. See LICENSE for details.

#ifndef BALLISTICA_BASE_APP_PLATFORM_APP_PLATFORM_H_
#define BALLISTICA_BASE_APP_PLATFORM_APP_PLATFORM_H_

#include <cstdio>
#include <deque>
#include <mutex>
#include <string>

#include "ballistica/base/base.h"
#include "ballistica/shared/python/python_ref.h"

namespace ballistica::base {

/// Various high level app functionality is contained here to be implemented
/// by platform-specific subclasses. These platform implementations can
/// then be composed with app-adapters to yield an app.
class AppPlatform {
 public:
  AppPlatform();

  /// Called after our singleton has been instantiated. Any construction
  /// functionality requiring virtual functions resolving to their final
  /// class versions can go here.
  virtual void PostInit();

#pragma mark APP EVENTS / LIFECYCLE --------------------------------------------

  // Logic thread callbacks.
  virtual void OnAppStart();
  virtual void OnAppSuspend();
  virtual void OnAppUnsuspend();
  virtual void OnAppShutdown();
  virtual void OnAppShutdownComplete();
  virtual void OnScreenSizeChange();
  virtual void ApplyAppConfig();

  /// Equivalent of fgets() but modified to not block process exit.
  auto SafeStdinFGetS(char* s, int n, FILE* iop) -> char*;

#pragma mark IN APP PURCHASES --------------------------------------------------

  void Purchase(const std::string& item);

  /// Restore purchases (currently only relevant on Apple platforms).
  virtual void RestorePurchases();

  /// Purchase was processed by the master-server and should now be completed
  /// locally.
  virtual void PurchaseAck(const std::string& purchase,
                           const std::string& order_id);

#pragma mark ENVIRONMENT -------------------------------------------------------

  /// Get a UUID for the current device that is meant to be publicly shared.
  /// This value will change occasionally due to OS updates, app updates, or
  /// other factors, so it can not be used as a permanent identifier, but it
  /// should remain constant over short periods and should not be easily
  /// changeable by the user, making it useful for purposes such as temporary
  /// server bans or spam prevention.
  auto GetPublicDeviceUUID() -> std::string;

  /// Called when the app should set itself up to intercept ctrl-c presses.
  virtual void SetupInterruptHandling();

#pragma mark ACCOUNTS ----------------------------------------------------------

  /// Called when a Python LoginAdapter is requesting an explicit sign-in.
  /// See the LoginAdapter class in Python for usage details.
  virtual void LoginAdapterGetSignInToken(const std::string& login_type,
                                          int attempt_id);
  /// Called when a Python LoginAdapter is informing us that a back-end is
  /// active/inactive. See the LoginAdapter class in Python for usage
  /// details.
  virtual void LoginAdapterBackEndActiveChange(const std::string& login_type,
                                               bool active);

#pragma mark WEB BROWSER -------------------------------------------------------

  /// Open the provided URL in a browser. Can be called from any thread.
  void OpenURL(const std::string& url);

  /// Do we provide a browser window that can show up over content?
  /// This can be used for simple tasks such as signing into accounts
  /// without leaving the app. It is assumed that only one overlay browser
  /// can exist at a time.
  virtual auto OverlayWebBrowserIsSupported() -> bool;

  /// Open the provided URL in an overlay web browser. Can be called from
  /// any thread.
  void OverlayWebBrowserOpenURL(const std::string& url);

  auto OverlayWebBrowserIsOpen() -> bool;

  /// Overlay web browser implementations should call this when they
  /// close, or if they fail to open. Can be called from any thread.
  void OverlayWebBrowserOnClose();

  /// Close any open overlay web browser. Can be called from any thread.
  void OverlayWebBrowserClose();

#pragma mark STRING EDITOR -----------------------------------------------------

  /// Do we define a platform-specific string editor? This is something like
  /// a text view popup which allows the use of default OS input methods
  /// such as on-screen-keyboards.
  virtual auto HaveStringEditor() -> bool;

  /// Trigger a string edit for the provided StringEditAdapter Python obj.
  /// This should only be called once the edit-adapter has been verified as
  /// being the globally active one. Must be called from the logic thread.
  void InvokeStringEditor(PyObject* string_edit_adapter);

  /// Should be called by platform StringEditor to apply a value.
  /// Submit means the commit came from an enter-equivalent gesture
  /// (keyboard action key, send button) and should also trigger the
  /// edit target's return-press action, matching desktop inline
  /// editing; a non-submit apply just stores the value.
  /// Must be called in the logic thread.
  void StringEditorApply(const std::string& val, bool submit);

  /// Should be called by platform StringEditor to signify a cancel.
  /// Must be called in the logic thread.
  void StringEditorCancel();

#pragma mark DEVICE CAPABILITIES -----------------------------------------------

  /// Does this device have gyroscope hardware feeding
  /// Input::PushGyroEvent()? Lets UI hide gyro-related options on
  /// hardware that will never produce a sample -- including phones and
  /// tablets that simply ship without the sensor -- rather than guessing
  /// from the platform name. The value is queried once and cached (gyro
  /// hardware does not come and go).
  auto HasGyro() -> bool;

#pragma mark MISC --------------------------------------------------------------

  auto ran_base_post_init() const { return ran_base_post_init_; }

  /// Do we support opening dirs exteranlly? (via finder, windows explorer,
  /// etc.)
  virtual auto SupportsOpenDirExternally() -> bool;

  /// Open a directory using the system default method (Finder, etc.)
  virtual void OpenDirExternally(const std::string& path);

  /// Should we offer a way to revisit ad privacy (consent) choices? True
  /// only where an ad consent SDK says the user's region requires it.
  /// Any thread.
  virtual auto AdPrivacyOptionsRequired() -> bool;

  /// Show the ad consent SDK's privacy options form.
  virtual void ShowAdPrivacyOptions();

  /// Open a file using the system default method (in another app, etc.)
  virtual void OpenFileExternally(const std::string& path);

 protected:
  /// Pop up a text edit dialog. `kind` is a babase.StringEditKind value
  /// ('default', 'chat', ...) hinting at presentation (keyboard action
  /// labels, chrome visibility, etc).
  virtual void DoInvokeStringEditor(const std::string& title,
                                    const std::string& value,
                                    std::optional<int> max_chars,
                                    bool is_password, const std::string& kind);

  /// Open the provided URL in a browser. This will always be called in the
  /// main thread.
  virtual void DoOpenURL(const std::string& url);

  /// Open the provided URL in the overlay browser. This will always be called
  /// in the main thread.
  virtual void DoOverlayWebBrowserOpenURL(const std::string& url);

  /// Should close any existing overlay web browser. This will always be called
  /// in the main thread.
  virtual void DoOverlayWebBrowserClose();

  /// Make a purchase.
  virtual void DoPurchase(const std::string& item);

  /// Platforms with gyro hardware plumbing should override this. Defaults
  /// to false, so a platform that never feeds gyro samples needs no code
  /// here at all.
  virtual auto DoHasGyro() -> bool;

  virtual ~AppPlatform();

 private:
  int SmartGetC_(FILE* stream);

  bool ran_base_post_init_{};
  bool web_overlay_open_{};
  bool have_gyro_{};
  bool have_gyro_value_{};
  PythonRef string_edit_adapter_{};
  std::string public_device_uuid_;
  std::deque<char> stdin_buffer_;
  std::mutex web_overlay_mutex_;
};

}  // namespace ballistica::base

#endif  // BALLISTICA_BASE_APP_PLATFORM_APP_PLATFORM_H_
