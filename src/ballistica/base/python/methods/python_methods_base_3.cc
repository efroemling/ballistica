// Released under the MIT License. See LICENSE for details.

#include "ballistica/base/python/methods/python_methods_base_3.h"

#include <cmath>
#include <list>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include "ballistica/base/app_adapter/app_adapter.h"
#include "ballistica/base/app_mode/app_mode.h"
#include "ballistica/base/app_platform/app_platform.h"
#include "ballistica/base/assets/sound_asset.h"
#include "ballistica/base/graphics/graphics.h"
#include "ballistica/base/input/input.h"
#include "ballistica/base/logic/logic.h"
#include "ballistica/base/python/base_python.h"
#include "ballistica/base/python/class/python_class_simple_sound.h"
#include "ballistica/base/python/support/python_context_call.h"
#include "ballistica/base/support/app_config.h"
#include "ballistica/base/ui/dev_console.h"
#include "ballistica/base/ui/ui.h"
#include "ballistica/core/platform/platform.h"
#include "ballistica/shared/foundation/event_loop.h"
#include "ballistica/shared/foundation/macros.h"
#include "ballistica/shared/generic/native_stack_trace.h"
#include "ballistica/shared/generic/utils.h"
#include "ballistica/shared/math/matrix44f.h"
#include "ballistica/shared/math/rect.h"
#include "ballistica/shared/python/python.h"
#include "external/monocypher/monocypher-ed25519.h"

namespace ballistica::base {

// Ignore signed bitwise warnings; python macros do it quite a bit.
#pragma clang diagnostic push
#pragma ide diagnostic ignored "hicpp-signed-bitwise"
#pragma ide diagnostic ignored "RedundantCast"

// ---------------------------- getsimplesound --------------------------------

// Legacy bare-name sound load. No first-party caller remains: the
// public ``babase.getsimplesound()`` is now an inert Python shim
// (``babase/_assetref.py``) that warns and returns a silent sound, and
// everything else loads through asset-package wrappers
// (``apsimplesoundget`` below). This native twin stays only so a mod
// reaching into the private ``_babase`` module keeps the old behavior
// until api 9 support ends, at which point both it and the shim go.
static auto PyGetSimpleSound(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* name;
  static const char* kwlist[] = {"name", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &name)) {
    return nullptr;
  }
  BA_PRECONDITION(g_base->InLogicThread());
  BA_PRECONDITION(g_base->assets->asset_loads_allowed());
  Assets::FailOnAssetPackagePath(name, "getsimplesound");
  {
    Assets::AssetListLock lock;
    Object::Ref<SoundAsset> sound = g_base->assets->GetSound(name);
    return PythonClassSimpleSound::Create(sound.get());
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetSimpleSoundDef = {
    "getsimplesound",               // name
    (PyCFunction)PyGetSimpleSound,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "getsimplesound(name: str) -> SimpleSound\n"
    "\n"
    ":meta private:",
};

// -------------------------- apsimplesoundget --------------------------------

static auto PyApSimpleSoundGet(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  int64_t apvernum;
  const char* name;
  static const char* kwlist[] = {"apvernum", "name", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "Ls", const_cast<char**>(kwlist), &apvernum, &name)) {
    return nullptr;
  }
  // The engine keys packages by numeric id as text.
  std::string apverid = std::to_string(apvernum);
  BA_PRECONDITION(g_base->InLogicThread());
  BA_PRECONDITION(g_base->assets->asset_loads_allowed());
  {
    Assets::AssetListLock lock;
    Object::Ref<SoundAsset> sound =
        g_base->assets->GetPackageSound(apverid, name);
    return PythonClassSimpleSound::Create(sound.get());
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyApSimpleSoundGetDef = {
    "apsimplesoundget",               // name
    (PyCFunction)PyApSimpleSoundGet,  // method
    METH_VARARGS | METH_KEYWORDS,     // flags

    "apsimplesoundget(apvernum: int, name: str) -> SimpleSound\n"
    "\n"
    "Load a simple sound from an asset-package (internal).\n"
    "\n"
    "Do not call this directly; asset-package assets should be accessed\n"
    "through their package's generated Python wrapper module, which routes\n"
    "through this call. Requires a fully-qualified '<apvernum>:<path>'\n"
    "asset name.\n"
    "\n"
    ":meta private:",
};

// ----------------------- set_main_ui_input_device ----------------------------

static auto PySetMainUIInputDevice(PyObject* self, PyObject* args,
                                   PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  static const char* kwlist[] = {"input_device_id", nullptr};
  PyObject* input_device_id_obj = Py_None;
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "O",
                                   const_cast<char**>(kwlist),
                                   &input_device_id_obj)) {
    return nullptr;
  }
  InputDevice* device{};
  if (input_device_id_obj != Py_None) {
    device = g_base->input->GetInputDevice(Python::GetInt(input_device_id_obj));
    if (!device) {
      throw Exception("Invalid input-device id.");
    }
  }
  g_base->ui->SetMainUIInputDevice(device);

  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetMainUIInputDeviceDef = {
    "set_main_ui_input_device",           // name
    (PyCFunction)PySetMainUIInputDevice,  // method
    METH_VARARGS | METH_KEYWORDS,         // flags

    "set_main_ui_input_device(input_device_id: int | None)"
    " -> None\n"
    "\n"
    "Sets the input-device that currently owns the main ui.\n"
    "\n"
    ":meta private:",
};

// ------------------------------ set_ui_scale ---------------------------------

static auto PySetUIScale(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());

  const char* scalestr;

  static const char* kwlist[] = {"scale", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &scalestr)) {
    return nullptr;
  }

  // FIXME: Should have this take an enum directly once we have an easy way
  // to share enums between Python/CPP.
  UIScale scale;
  if (!strcmp(scalestr, "small")) {
    scale = UIScale::kSmall;
  } else if (!strcmp(scalestr, "medium")) {
    scale = UIScale::kMedium;
  } else if (!strcmp(scalestr, "large")) {
    scale = UIScale::kLarge;
  } else {
    throw Exception("Invalid scale value.", PyExcType::kValue);
  }
  g_base->SetUIScale(scale);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetUIScaleDef = {
    "set_ui_scale",                // name
    (PyCFunction)PySetUIScale,     // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "set_ui_scale(scale: str)"
    " -> None\n"
    "\n"
    ":meta private:",
};
// ------------------------------ set_ui_scale ---------------------------------

static auto PyGetUIScale(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());

  // FIXME: Should have this return enums directly once we have an easy way
  // to share enums between Python/CPP.
  auto scale = g_base->ui->uiscale();

  const char* val;
  switch (scale) {
    case UIScale::kSmall:
      val = "small";
      break;
    case UIScale::kMedium:
      val = "medium";
      break;
    case UIScale::kLarge:
      val = "large";
      break;
    default:
      throw Exception("Unhandled scale value.");
  }
  return PyUnicode_FromString(val);

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetUIScaleDef = {
    "get_ui_scale",             // name
    (PyCFunction)PyGetUIScale,  // method
    METH_NOARGS,                // flags

    "get_ui_scale()"
    " -> str\n"
    "\n"
    ":meta private:",
};

// ----------------------------- hastouchscreen --------------------------------

static auto PyHasTouchScreen(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  assert(g_base->InLogicThread());
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  BA_PRECONDITION(g_base->InLogicThread());
  if (g_base && g_base->input->touch_input() != nullptr) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyHasTouchScreenDef = {
    "hastouchscreen",               // name
    (PyCFunction)PyHasTouchScreen,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "hastouchscreen() -> bool\n"
    "\n"
    "Return whether a touchscreen is present on the current device.\n"
    "\n"
    ":meta private:",
};

// -------------------------------- hasgyro ------------------------------------

static auto PyHasGyro(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  if (g_base->platform->HasGyro()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyHasGyroDef = {
    "hasgyro",                     // name
    (PyCFunction)PyHasGyro,        // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "hasgyro() -> bool\n"
    "\n"
    "Return whether gyroscope hardware is present on the current device.\n"
    "\n"
    "Prefer this over testing platform names when gating gyro-related\n"
    "functionality; plenty of phones and tablets ship without the sensor,\n"
    "and TV devices never have one.",
};

// ------------------------- clipboard_is_supported ----------------------------

static auto PyClipboardIsSupported(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->ClipboardIsSupported()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyClipboardIsSupportedDef = {
    "clipboard_is_supported",             // name
    (PyCFunction)PyClipboardIsSupported,  // method
    METH_NOARGS,                          // flags

    "clipboard_is_supported() -> bool\n"
    "\n"
    "Return whether this platform supports clipboard operations at all.\n"
    "\n"
    "If this returns False, UIs should not show 'copy to clipboard'\n"
    "buttons, etc.",
};

// --------------------------- clipboard_has_text ------------------------------

static auto PyClipboardHasText(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->ClipboardHasText()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyClipboardHasTextDef = {
    "clipboard_has_text",             // name
    (PyCFunction)PyClipboardHasText,  // method
    METH_NOARGS,                      // flags

    "clipboard_has_text() -> bool\n"
    "\n"
    "Return whether there is currently text on the clipboard.\n"
    "\n"
    "This will return False if no system clipboard is available; no need\n"
    " to call :meth:`~babase.clipboard_is_supported()` separately.",
};

// --------------------------- clipboard_set_text ------------------------------

static auto PyClipboardSetText(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* value;
  static const char* kwlist[] = {"value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &value)) {
    return nullptr;
  }
  g_base->ClipboardSetText(value);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyClipboardSetTextDef = {
    "clipboard_set_text",             // name
    (PyCFunction)PyClipboardSetText,  // method
    METH_VARARGS | METH_KEYWORDS,     // flags

    "clipboard_set_text(value: str) -> None\n"
    "\n"
    "Copy a string to the system clipboard.\n"
    "\n"
    "Ensure that :meth:`~babase.clipboard_is_supported()` returns True before\n"
    "adding buttons/etc. that make use of this functionality.",
};

// --------------------------- clipboard_get_text ------------------------------

// REMOVE WHEN API 9 SUPPORT ENDS
static auto PyClipboardGetText(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (PyErr_WarnEx(PyExc_DeprecationWarning,
                   "clipboard_get_text() will be removed when api 9 support"
                   " ends; use clipboard_get_text_async() instead.",
                   1)
      == -1) {
    return nullptr;
  }
  return PyUnicode_FromString(g_base->ClipboardGetText().c_str());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyClipboardGetTextDef = {
    "clipboard_get_text",             // name
    (PyCFunction)PyClipboardGetText,  // method
    METH_NOARGS,                      // flags

    "clipboard_get_text() -> str\n"
    "\n"
    "Return text currently on the system clipboard.\n"
    "\n"
    "Ensure that :meth:`~babase.clipboard_has_text()` returns True before\n"
    "calling this function.\n"
    "\n"
    ".. deprecated:: 1.8.0\n"
    "   Use :meth:`~babase.clipboard_get_text_async()`.\n"
    "   Will be removed when api 9 support ends.",
};

// ------------------------ clipboard_get_text_async ---------------------------

static auto PyClipboardGetTextAsync(PyObject* self, PyObject* args,
                                    PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  PyObject* call_obj{};
  static const char* kwlist[] = {"call", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "O",
                                   const_cast<char**>(kwlist), &call_obj)) {
    return nullptr;
  }
  if (!PyCallable_Check(call_obj)) {
    throw Exception("Object is not callable.", PyExcType::kType);
  }

  // Wrap their callable in a context-call so it runs in the context
  // that kicked this off, and hand it over to the engine's async fetch.
  auto context_call{Object::New<PythonContextCall>(call_obj)};
  g_base->ClipboardGetTextAsync(
      [context_call](std::optional<std::string> text) {
        assert(g_base->InLogicThread());
        PythonRef callargs(text ? Py_BuildValue("(s)", text->c_str())
                                : Py_BuildValue("(O)", Py_None),
                           PythonRef::kSteal);
        context_call->Run(callargs);
      });
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyClipboardGetTextAsyncDef = {
    "clipboard_get_text_async",            // name
    (PyCFunction)PyClipboardGetTextAsync,  // method
    METH_VARARGS | METH_KEYWORDS,          // flags

    "clipboard_get_text_async(call: Callable[[str | None], None]) -> None\n"
    "\n"
    "Fetch text from the system clipboard asynchronously.\n"
    "\n"
    "The provided callback will be run in the logic thread and passed\n"
    "the fetched text, or None if no text could be fetched for any\n"
    "reason (clipboard unsupported on this build, no text present,\n"
    "access denied by the OS, etc.).\n"
    "\n"
    "On some platforms, fetching clipboard contents can require\n"
    "the OS to ask the user for permission; the async nature of this\n"
    "call allows the app to keep running normally while that happens.\n"
    "Note that in such cases the callback may not run until the user\n"
    "responds (or may never run at all).",
};

// ------------------------------ setup_sigint ---------------------------------

static auto PySetUpSigInt(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base) {
    g_base->platform->SetupInterruptHandling();
  } else {
    g_core->logging->Log(LogName::kBa, LogLevel::kError,
                         "setup_sigint called before g_base exists.");
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetUpSigIntDef = {
    "setup_sigint",              // name
    (PyCFunction)PySetUpSigInt,  // method
    METH_NOARGS,                 // flags

    "setup_sigint() -> None\n"
    "\n"
    ":meta private:",
};

// ---------------------------- have_permission --------------------------------

static auto PyHavePermission(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  Permission permission;
  PyObject* permission_obj;
  static const char* kwlist[] = {"permission", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "O", const_cast<char**>(kwlist), &permission_obj)) {
    return nullptr;
  }

  permission = g_base->python->GetPyEnum_Permission(permission_obj);

  if (g_core->platform->HavePermission(permission)) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyHavePermissionDef = {
    "have_permission",              // name
    (PyCFunction)PyHavePermission,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "have_permission(permission: babase.Permission) -> bool\n"
    "\n"
    ":meta private:",
};

// --------------------------- request_permission ------------------------------

static auto PyRequestPermission(PyObject* self, PyObject* args,
                                PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  Permission permission;
  PyObject* permission_obj;
  static const char* kwlist[] = {"permission", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "O", const_cast<char**>(kwlist), &permission_obj)) {
    return nullptr;
  }

  permission = g_base->python->GetPyEnum_Permission(permission_obj);
  g_core->platform->RequestPermission(permission);

  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyRequestPermissionDef = {
    "request_permission",              // name
    (PyCFunction)PyRequestPermission,  // method
    METH_VARARGS | METH_KEYWORDS,      // flags

    "request_permission(permission: babase.Permission) -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------- can_request_permission ----------------------------

static auto PyCanRequestPermission(PyObject* self, PyObject* args,
                                   PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  PyObject* permission_obj;
  static const char* kwlist[] = {"permission", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "O", const_cast<char**>(kwlist), &permission_obj)) {
    return nullptr;
  }
  Permission permission = g_base->python->GetPyEnum_Permission(permission_obj);
  if (g_core->platform->CanRequestPermission(permission)) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyCanRequestPermissionDef = {
    "can_request_permission",             // name
    (PyCFunction)PyCanRequestPermission,  // method
    METH_VARARGS | METH_KEYWORDS,         // flags

    "can_request_permission(permission: babase.Permission) -> bool\n"
    "\n"
    "Whether requesting a permission can still show a system prompt.\n"
    "\n"
    "False once the user has denied it for good; it can then only be\n"
    "granted in system settings.\n"
    "\n"
    ":meta private:",
};

// ------------------- add_network_availability_callback -----------------------

static auto PyAddNetworkAvailabilityCallback(PyObject* self, PyObject* args,
                                             PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  // No logic-thread precondition: registration just stores a
  // Python callable and forwards it to the platform layer. The
  // platform-layer callback fires on whatever thread, and the
  // wrapping lambda acquires the GIL itself. So registration is
  // safe from any Python-running thread.
  PyObject* call_obj;
  static const char* kwlist[] = {"call", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "O",
                                   const_cast<char**>(kwlist), &call_obj)) {
    return nullptr;
  }
  if (!PyCallable_Check(call_obj)) {
    PyErr_SetString(PyExc_TypeError, "'call' must be callable.");
    return nullptr;
  }
  // Underlying contract has no deregistration; the callable lives
  // for the app's lifetime, so we just retain a reference and never
  // release it.
  Py_INCREF(call_obj);
  g_core->platform->AddNetworkAvailabilityCallback([call_obj](bool available) {
    // Callback may fire on any thread; acquire the GIL before
    // touching Python.
    Python::ScopedInterpreterLock gil;
    PyObject* py_args = Py_BuildValue("(O)", available ? Py_True : Py_False);
    PyObject* result = PyObject_Call(call_obj, py_args, nullptr);
    Py_DECREF(py_args);
    if (result == nullptr) {
      // Don't propagate; print and clear so subsequent
      // invocations still fire.
      PyErr_Print();
      PyErr_Clear();
    } else {
      Py_DECREF(result);
    }
  });
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyAddNetworkAvailabilityCallbackDef = {
    "add_network_availability_callback",            // name
    (PyCFunction)PyAddNetworkAvailabilityCallback,  // method
    METH_VARARGS | METH_KEYWORDS,                   // flags

    "add_network_availability_callback(call: Callable[[bool], None])"
    " -> None\n"
    "\n"
    ":meta private:",
};

// ----------------------------- in_logic_thread -------------------------------

static auto PyInLogicThread(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  if (g_base->InLogicThread()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyInLogicThreadDef = {
    "in_logic_thread",             // name
    (PyCFunction)PyInLogicThread,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "in_logic_thread() -> bool\n"
    "\n"
    "Return whether the current thread is the logic thread.\n"
    "\n"
    "The logic thread is where a large amount of app code runs, and\n"
    "various functionality expects to only be used from there.",
};

// ------------------------------ in_main_menu ---------------------------------

static auto PyInMainMenu(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  BA_PRECONDITION(g_base->InLogicThread());
  if (g_base->app_mode()->IsInMainMenu()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyInMainMenuDef = {
    "in_main_menu",                // name
    (PyCFunction)PyInMainMenu,     // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "in_main_menu() -> bool\n"
    "\n"
    "Are we currently in a main-menu (as opposed to gameplay)?\n"
    "\n"
    ":meta private:",
};

// ----------------------------- set_thread_name -------------------------------

static auto PySetThreadName(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* name;
  static const char* kwlist[] = {"name", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &name)) {
    return nullptr;
  }
  g_core->platform->SetCurrentThreadName(name);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetThreadNameDef = {
    "set_thread_name",             // name
    (PyCFunction)PySetThreadName,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "set_thread_name(name: str) -> None\n"
    "\n"
    "Set the name of the current thread (on platforms where available).\n"
    "\n"
    "Thread names are only for debugging and should not be used in logic,\n"
    "as naming behavior can vary across platforms.\n"
    "\n"
    ":meta private:"};

// ---------------------------- get_thread_name ------------------------------

static auto PyGetThreadName(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  return PyUnicode_FromString(g_core->CurrentThreadName().c_str());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetThreadNameDef = {
    "get_thread_name",             // name
    (PyCFunction)PyGetThreadName,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "get_thread_name() -> str\n"
    "\n"
    "Return the name of the current thread.\n"
    "\n"
    "This may vary depending on platform and should not be used in logic;\n"
    "only for debugging.\n"
    "\n"
    ":meta private:",
};

// -------------------------------- ehv ----------------------------------------

// Returns an extra hash value that can be incorporated into security
// checks; this contains things like whether console commands have been run,
// etc.
auto PyExtraHashValue(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  const char* h = ((g_core->user_ran_commands() || g_core->workspaces_in_use())
                       ? "cjief3l"
                       : "wofocj8");
  return PyUnicode_FromString(h);
  BA_PYTHON_CATCH;
}

static PyMethodDef PyExtraHashValueDef = {
    "ehv",                          // name
    (PyCFunction)PyExtraHashValue,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "ehv() -> None\n"
    "\n"
    ":meta private:",
};

// ----------------------------- get_idle_time ---------------------------------

static auto PyGetIdleTime(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  return PyLong_FromLong(static_cast_check_fit<long>(  // NOLINT
      g_base->input ? g_base->input->input_idle_time() : 0));
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetIdleTimeDef = {
    "get_idle_time",  // name
    PyGetIdleTime,    // method
    METH_VARARGS,     // flags
    "get_idle_time() -> int\n"
    "\n"
    "Returns the amount of time since any game input has been received.\n"
    "\n"
    ":meta private:",
};

// ------------------------- has_user_run_commands -----------------------------

static auto PyHasUserRunCommands(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_core->user_ran_commands()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyHasUserRunCommandsDef = {
    "has_user_run_commands",  // name
    PyHasUserRunCommands,     // method
    METH_VARARGS,             // flags
    "has_user_run_commands() -> bool\n"
    "\n"
    ":meta private:",
};

// ---------------------------- workspaces_in_use ------------------------------

static auto PyWorkspacesInUse(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_core->workspaces_in_use()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyWorkspacesInUseDef = {
    "workspaces_in_use",  // name
    PyWorkspacesInUse,    // method
    METH_VARARGS,         // flags
    "workspaces_in_use() -> bool\n"
    "\n"
    "Return whether workspace functionality was ever enabled this run.\n"
    "\n"
    ":meta private:"};

// ------------------------- contains_python_dist ------------------------------

static auto PyContainsPythonDist(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_buildconfig.contains_python_dist()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyContainsPythonDistDef = {
    "contains_python_dist",  // name
    PyContainsPythonDist,    // method
    METH_VARARGS,            // flags
    "contains_python_dist() -> bool\n"
    "\n"
    ":meta private:",
};

// ------------------------- debug_print_py_err --------------------------------

static auto PyDebugPrintPyErr(PyObject* self, PyObject* args) -> PyObject* {
  if (PyErr_Occurred()) {
    // We pass zero here to avoid grabbing references to this exception
    // which can cause objects to stick around and trip up our deletion
    // checks (nodes, actors existing after their games have ended).
    PyErr_PrintEx(0);
    PyErr_Clear();
  }
  Py_RETURN_NONE;
}

static PyMethodDef PyDebugPrintPyErrDef = {
    "debug_print_py_err",  // name
    PyDebugPrintPyErr,     // method
    METH_VARARGS,          // flags

    "debug_print_py_err() -> None\n"
    "\n"
    "Debugging func for tracking leaked Python errors in the C++ layer.\n"
    "\n"
    ":meta private:",
};

// ----------------------------- print_context ---------------------------------

static auto PyPrintContext(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  Python::PrintContextAuto();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyPrintContextDef = {
    "print_context",               // name
    (PyCFunction)PyPrintContext,   // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "print_context() -> None\n"
    "\n"
    "Prints info about the current context state; for debugging.\n"
    "\n"
    ":meta private:",
};

// --------------------------- print_load_info ---------------------------------

static auto PyPrintLoadInfo(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  g_base->assets->PrintLoadInfo();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyPrintLoadInfoDef = {
    "print_load_info",             // name
    (PyCFunction)PyPrintLoadInfo,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "print_load_info() -> None\n"
    "\n"
    ":meta private:",
};

// -------------------------- get_replays_dir ----------------------------------

static auto PyGetReplaysDir(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  return PyUnicode_FromString(g_core->platform->GetReplaysDir().c_str());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetReplaysDirDef = {
    "get_replays_dir",             // name
    (PyCFunction)PyGetReplaysDir,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "get_replays_dir() -> str\n"
    "\n"
    ":meta private:",
};

// --------------------- get_appconfig_default_value ---------------------------

static auto PyGetAppConfigDefaultValue(PyObject* self, PyObject* args,
                                       PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* key = "";
  static const char* kwlist[] = {"key", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &key)) {
    return nullptr;
  }
  const AppConfig::Entry* entry = g_base->app_config->GetEntry(key);
  if (entry == nullptr) {
    throw Exception("Invalid config value '" + std::string(key) + "'",
                    PyExcType::kValue);
  }
  switch (entry->GetType()) {
    case AppConfig::Entry::Type::kString:
      return PyUnicode_FromString(entry->DefaultStringValue().c_str());
    case AppConfig::Entry::Type::kInt:
      return PyLong_FromLong(entry->DefaultIntValue());
    case AppConfig::Entry::Type::kFloat:
      return PyFloat_FromDouble(entry->DefaultFloatValue());
    case AppConfig::Entry::Type::kBool:
      if (entry->DefaultBoolValue()) {
        Py_RETURN_TRUE;
      }
      Py_RETURN_FALSE;
    default:
      throw Exception(PyExcType::kValue);
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetAppConfigDefaultValueDef = {
    "get_appconfig_default_value",            // name
    (PyCFunction)PyGetAppConfigDefaultValue,  // method
    METH_VARARGS | METH_KEYWORDS,             // flags

    "get_appconfig_default_value(key: str) -> Any\n"
    "\n"
    ":meta private:",
};

// ---------------------- get_appconfig_builtin_keys ---------------------------

static auto PyAppConfigGetBuiltinKeys(PyObject* self, PyObject* args,
                                      PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  PythonRef list(PyList_New(0), PythonRef::kSteal);
  for (auto&& i : g_base->app_config->entries_by_name()) {
    PyList_Append(list.get(), PyUnicode_FromString(i.first.c_str()));
  }
  return list.HandOver();
  BA_PYTHON_CATCH;
}

static PyMethodDef PyAppConfigGetBuiltinKeysDef = {
    "get_appconfig_builtin_keys",            // name
    (PyCFunction)PyAppConfigGetBuiltinKeys,  // method
    METH_VARARGS | METH_KEYWORDS,            // flags

    "get_appconfig_builtin_keys() -> list[str]\n"
    "\n"
    ":meta private:",
};

// ------------------- suppress_config_and_state_writes ------------------------

static auto PySuppressConfigAndStateWrites(PyObject* self, PyObject* args,
                                           PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  g_base->set_config_and_state_writes_suppressed(true);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySuppressConfigAndStateWritesDef = {
    "suppress_config_and_state_writes",           // name
    (PyCFunction)PySuppressConfigAndStateWrites,  // method
    METH_NOARGS,                                  // flags

    "suppress_config_and_state_writes() -> None\n"
    "\n"
    "Disable subsequent writes of app config and state files by the engine.\n"
    "\n"
    "This can be used by tools intending to manipulate these files\n"
    "manually. Such tools should be sure to restart or quit the app\n"
    "when done to restore normal behavior.\n"};

// ----------------- get_suppress_config_and_state_writes ----------------------

static auto PyGetSuppressConfigAndStateWrites(PyObject* self, PyObject* args,
                                              PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->config_and_state_writes_suppressed()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetSuppressConfigAndStateWritesDef = {
    "get_suppress_config_and_state_writes",          // name
    (PyCFunction)PyGetSuppressConfigAndStateWrites,  // method
    METH_NOARGS,                                     // flags

    "get_suppress_config_and_state_writes() -> None\n"
    "\n"
    "Are config and state writes suppressed?\n"
    "\n"
    "This can be used by tools intending to manipulate these files\n"
    "manually. Such tools should be sure to restart or quit the app\n"
    "when done to restore normal behavior.\n"};

// ---------------------- resolve_appconfig_value ------------------------------

static auto PyResolveAppConfigValue(PyObject* self, PyObject* args,
                                    PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  const char* key;
  static const char* kwlist[] = {"key", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &key)) {
    return nullptr;
  }
  auto entry = g_base->app_config->GetEntry(key);
  if (entry == nullptr) {
    throw Exception("Invalid config key '" + std::string(key) + "'.",
                    PyExcType::kKey);
  }
  switch (entry->GetType()) {
    case AppConfig::Entry::Type::kString:
      return PyUnicode_FromString(entry->StringValue().c_str());
    case AppConfig::Entry::Type::kInt:
      return PyLong_FromLong(entry->IntValue());
    case AppConfig::Entry::Type::kFloat:
      return PyFloat_FromDouble(entry->FloatValue());
    case AppConfig::Entry::Type::kBool:
      if (entry->BoolValue()) {
        Py_RETURN_TRUE;
      }
      Py_RETURN_FALSE;

    default:
      throw Exception(PyExcType::kValue);
  }
  BA_PYTHON_CATCH;
}

static PyMethodDef PyResolveAppConfigValueDef = {
    "resolve_appconfig_value",             // name
    (PyCFunction)PyResolveAppConfigValue,  // method
    METH_VARARGS | METH_KEYWORDS,          // flags

    "resolve_appconfig_value(key: str) -> Any\n"
    "\n"
    ":meta private:",
};

// --------------------- set_platform_misc_read_vals ---------------------------

static auto PySetPlatformMiscReadVals(PyObject* self, PyObject* args,
                                      PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  PyObject* vals_obj;
  static const char* kwlist[] = {"mode", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "O",
                                   const_cast<char**>(kwlist), &vals_obj)) {
    return nullptr;
  }
  std::string vals = Python::GetString(vals_obj);
  g_core->platform->SetPlatformMiscReadVals(vals);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetPlatformMiscReadValsDef = {
    "set_platform_misc_read_vals",           // name
    (PyCFunction)PySetPlatformMiscReadVals,  // method
    METH_VARARGS | METH_KEYWORDS,            // flags

    "set_platform_misc_read_vals(mode: str) -> None\n"
    "\n"
    ":meta private:",
};

// --------------------- increment_analytics_count -----------------------------

auto PyIncrementAnalyticsCount(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* name;
  int increment = 1;
  static const char* kwlist[] = {"name", "increment", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "s|p", const_cast<char**>(kwlist), &name, &increment))
    g_core->platform->IncrementAnalyticsCount(name, increment);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyIncrementAnalyticsCountDef = {
    "increment_analytics_count",             // name
    (PyCFunction)PyIncrementAnalyticsCount,  // method
    METH_VARARGS | METH_KEYWORDS,            // flags

    "increment_analytics_count(name: str, increment: int = 1) -> None\n"
    "\n"
    ":meta private:",
};

// -------------------- increment_analytics_count_raw --------------------------

static auto PyIncrementAnalyticsCountRaw(PyObject* self, PyObject* args,
                                         PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* name;
  int increment = 1;
  static const char* kwlist[] = {"name", "increment", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "s|i", const_cast<char**>(kwlist), &name, &increment))
    g_core->platform->IncrementAnalyticsCountRaw(name, increment);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyIncrementAnalyticsCountRawDef = {
    "increment_analytics_counts_raw",           // name
    (PyCFunction)PyIncrementAnalyticsCountRaw,  // method
    METH_VARARGS | METH_KEYWORDS,               // flags

    "increment_analytics_counts_raw(name: str, increment: int = 1) -> None\n"
    "\n"
    ":meta private:",
};

// ------------------- increment_analytics_count_raw_2 -------------------------

static auto PyIncrementAnalyticsCountRaw2(PyObject* self, PyObject* args,
                                          PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* name;
  int uses_increment = 1;
  int increment = 1;
  static const char* kwlist[] = {"name", "uses_increment", "increment",
                                 nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s|ii",
                                   const_cast<char**>(kwlist), &name,
                                   &uses_increment, &increment)) {
    return nullptr;
  }
  g_core->platform->IncrementAnalyticsCountRaw2(name, uses_increment,
                                                increment);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyIncrementAnalyticsCountRaw2Def = {
    "increment_analytics_count_raw_2",           // name
    (PyCFunction)PyIncrementAnalyticsCountRaw2,  // method
    METH_VARARGS | METH_KEYWORDS,                // flags

    "increment_analytics_count_raw_2(name: str,\n"
    "  uses_increment: int = 1, increment: int = 1) -> None\n"
    "\n"
    ":meta private:",
};

// ---------------------- submit_analytics_counts ------------------------------

static auto PySubmitAnalyticsCounts(PyObject* self, PyObject* args,
                                    PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  g_core->platform->SubmitAnalyticsCounts();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySubmitAnalyticsCountsDef = {
    "submit_analytics_counts",             // name
    (PyCFunction)PySubmitAnalyticsCounts,  // method
    METH_VARARGS | METH_KEYWORDS,          // flags

    "submit_analytics_counts() -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------- set_analytics_screen ------------------------------

static auto PySetAnalyticsScreen(PyObject* self, PyObject* args,
                                 PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* screen;
  static const char* kwlist[] = {"screen", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &screen)) {
    return nullptr;
  }
  g_core->platform->SetAnalyticsScreen(screen);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetAnalyticsScreenDef = {
    "set_analytics_screen",             // name
    (PyCFunction)PySetAnalyticsScreen,  // method
    METH_VARARGS | METH_KEYWORDS,       // flags

    "set_analytics_screen(screen: str) -> None\n"
    "\n"
    "Used for analytics to see where in the app players spend their time.\n"
    "\n"
    "Generally called when opening a new window or entering some UI.\n"
    "'screen' should be a string description of an app location\n"
    "('Main Menu', etc.)\n"
    "\n"
    ":meta private:",
};

// ------------------ login_adapter_get_sign_in_token --------------------------

static auto PyLoginAdapterGetSignInToken(PyObject* self, PyObject* args,
                                         PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* login_type;
  int attempt_id;
  static const char* kwlist[] = {"login_type", "attempt_id", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "si",
                                   const_cast<char**>(kwlist), &login_type,
                                   &attempt_id)) {
    return nullptr;
  }
  g_base->platform->LoginAdapterGetSignInToken(login_type, attempt_id);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyLoginAdapterGetSignInTokenDef = {
    "login_adapter_get_sign_in_token",          // name
    (PyCFunction)PyLoginAdapterGetSignInToken,  // method
    METH_VARARGS | METH_KEYWORDS,               // flags

    "login_adapter_get_sign_in_token(login_type: str, attempt_id: int)"
    " -> None\n"
    "\n"
    ":meta private:",
};

// ----------------- login_adapter_back_end_active_change ----------------------

static auto PyLoginAdapterBackEndActiveChange(PyObject* self, PyObject* args,
                                              PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  const char* login_type;
  int active;
  static const char* kwlist[] = {"login_type", "active", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "sp",
                                   const_cast<char**>(kwlist), &login_type,
                                   &active)) {
    return nullptr;
  }
  g_base->platform->LoginAdapterBackEndActiveChange(login_type, active);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyLoginAdapterBackEndActiveChangeDef = {
    "login_adapter_back_end_active_change",          // name
    (PyCFunction)PyLoginAdapterBackEndActiveChange,  // method
    METH_VARARGS | METH_KEYWORDS,                    // flags

    "login_adapter_back_end_active_change(login_type: str, active: bool)"
    " -> None\n"
    "\n"
    ":meta private:",
};

// ---------------------- reload_language --------------------------------------

static auto PyReloadLanguage(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  PyObject* apvernums_obj;
  const char* plural_locale;
  const char* decimal_mark{"."};
  const char* duration_separator{" "};
  static const char* kwlist[] = {"apvernums", "plural_locale", "decimal_mark",
                                 "duration_separator", nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "Os|$ss", const_cast<char**>(kwlist), &apvernums_obj,
          &plural_locale, &decimal_mark, &duration_separator)) {
    return nullptr;
  }
  // The engine keys packages by numeric id as text.
  std::vector<std::string> apverids;
  for (int64_t apvernum : Python::GetInts64(apvernums_obj)) {
    apverids.emplace_back(std::to_string(apvernum));
  }
  assert(g_base->logic);
  g_base->assets->ReloadLanguage(apverids, plural_locale, decimal_mark,
                                 duration_separator);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyReloadLanguageDef = {
    "reload_language",              // name
    (PyCFunction)PyReloadLanguage,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "reload_language(apvernums: Sequence[int], plural_locale: str,"
    " *, decimal_mark: str = '.', duration_separator: str = ' ')"
    " -> None\n"
    "\n"
    ":meta private:\n"
    "\n"
    "(Re)build the native language string table (and per-package\n"
    "language-string tables) from the registered ``language`` buckets\n"
    "of the given asset-packages and notify subsystems of the language\n"
    "change. ``plural_locale`` is the resolved locale wire value\n"
    "driving CLDR plural selection; ``decimal_mark`` and\n"
    "``duration_separator`` are its number data for display-formatted\n"
    "params (durations, sizes).",
};

// ---------------------- get_resource -----------------------------------------

static auto PyGetResource(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* resource;
  PyObject* fallback_resource_obj = Py_None;
  static const char* kwlist[] = {"resource", "fallback_resource", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s|O",
                                   const_cast<char**>(kwlist), &resource,
                                   &fallback_resource_obj)) {
    return nullptr;
  }
  std::optional<std::string> result;
  if (fallback_resource_obj != Py_None) {
    if (!PyUnicode_Check(fallback_resource_obj)) {
      throw Exception("fallback_resource must be a string or None.",
                      PyExcType::kType);
    }
    std::string fr{PyUnicode_AsUTF8(fallback_resource_obj)};
    result = g_base->assets->GetResourceOrFallback(resource, &fr);
  } else {
    result = g_base->assets->GetResourceOrFallback(resource, nullptr);
  }
  if (result.has_value()) {
    return PyUnicode_FromString(result->c_str());
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetResourceDef = {
    "get_resource",                // name
    (PyCFunction)PyGetResource,    // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "get_resource(resource: str,\n"
    "             fallback_resource: str | None = None) -> str | None\n"
    "\n"
    ":meta private:\n"
    "\n"
    "Native resource lookup by full dot-path key, trying\n"
    "``fallback_resource`` on a miss. ``None`` if neither resolves.",
};

// ---------------------- translate --------------------------------------------

static auto PyTranslate(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  const char* category;
  const char* value;
  if (!PyArg_ParseTuple(args, "ss", &category, &value)) {
    return nullptr;
  }
  return PyUnicode_FromString(
      g_base->assets->GetTranslation(category, value).c_str());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyTranslateDef = {
    "translate",   // name
    PyTranslate,   // method
    METH_VARARGS,  // flags

    "translate(category: str, value: str) -> str\n"
    "\n"
    ":meta private:\n"
    "\n"
    "Native translate lookup; returns ``value`` itself when there is no\n"
    "translation (the legacy null-means-use-value convention).",
};

// -------------------- android_get_external_files_dir -------------------------

#pragma clang diagnostic push
#pragma ide diagnostic ignored "ConstantFunctionResult"

static auto PyAndroidGetExternalFilesDir(PyObject* self, PyObject* args,
                                         PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  if (g_buildconfig.platform_android()) {
    std::string path = g_core->platform->AndroidGetExternalFilesDir();
    if (path.empty()) {
      Py_RETURN_NONE;
    } else {
      assert(Utils::IsValidUTF8(path));
      return PyUnicode_FromString(path.c_str());
    }
  } else {
    throw Exception("Only valid on android.");
  }
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyAndroidGetExternalFilesDirDef = {
    "android_get_external_files_dir",           // name
    (PyCFunction)PyAndroidGetExternalFilesDir,  // method
    METH_VARARGS | METH_KEYWORDS,               // flags

    "android_get_external_files_dir() -> str\n"
    "\n"
    "Return the android external storage path, or None if there is none.\n"
    "\n"
    ":meta private:",
};

#pragma clang diagnostic pop

// ------------------------------- do_once -------------------------------------

static auto PyDoOnce(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->python->DoOnce()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDoOnceDef = {
    "do_once",                     // name
    (PyCFunction)PyDoOnce,         // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "do_once() -> bool\n"
    "\n"
    "Return whether this is the first time running a line of code.\n"
    "\n"
    "This is used by ``print_once()`` type calls to keep from overflowing\n"
    "logs. The call functions by registering the filename and line where\n"
    "The call is made from.  Returns True if this location has not been\n"
    "registered already, and False if it has.\n"
    "\n"
    "Example: This print will only fire for the first loop iteration::\n"
    "\n"
    "    for i in range(10):\n"
    "        if babase.do_once():\n"
    "            print('HelloWorld once from loop!')",
};

// ------------------------------- getapp --------------------------------------

static auto PyGetApp(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  static const char* kwlist[] = {nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "",
                                   const_cast<char**>(kwlist))) {
    return nullptr;
  }
  return g_base->python->objs().Get(BasePython::ObjID::kApp).NewRef();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetAppDef = {
    "getapp",                      // name
    (PyCFunction)PyGetApp,         // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "getapp() -> babase.App\n"
    "\n"
    ":meta private:",
};

// ------------------------------ lock_all_input -------------------------------

static auto PyLockAllInput(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  assert(g_base->InLogicThread());
  assert(g_base->input);
  g_base->input->LockAllInput(false, Python::PythonFileLocation());
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyLockAllInputDef = {
    "lock_all_input",  // name
    PyLockAllInput,    // method
    METH_VARARGS,      // flags

    "lock_all_input() -> None\n"
    "\n"
    "Prevent all keyboard, mouse, and gamepad events from being processed.\n"
    "\n"
    ":meta private:",
};

// ---------------------------- unlock_all_input -------------------------------

static auto PyUnlockAllInput(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  assert(g_base->InLogicThread());
  assert(g_base->input);
  g_base->input->UnlockAllInput(false, Python::PythonFileLocation());
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyUnlockAllInputDef = {
    "unlock_all_input",  // name
    PyUnlockAllInput,    // method
    METH_VARARGS,        // flags

    "unlock_all_input() -> None\n"
    "\n"
    "Resume normal keyboard, mouse, and gamepad event processing.\n"
    "\n"
    ":meta private:",
};

// --------------------------- native_stack_trace ------------------------------

static auto PyNativeStackTrace(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  assert(g_core);
  auto* trace = g_core->platform->GetNativeStackTrace();
  if (!trace) {
    Py_RETURN_NONE;
  }
  auto out = trace->FormatForDisplay();
  delete trace;
  return PyUnicode_FromString(out.c_str());
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyNativeStackTraceDef = {
    "native_stack_trace",             // name
    (PyCFunction)PyNativeStackTrace,  // method
    METH_NOARGS,                      // flags

    "native_stack_trace() -> str | None\n"
    "\n"
    "Return a native stack trace as a string, or None if not available.\n"
    "\n"
    "Stack traces contain different data and formatting across platforms.\n"
    "Only use them for debugging.",
};

// --------------------- supports_open_dir_externally --------------------------

static auto PySupportsOpenDirExternally(PyObject* self, PyObject* args,
                                        PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->platform->SupportsOpenDirExternally()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySupportsOpenDirExternallyDef = {
    "supports_open_dir_externally",            // name
    (PyCFunction)PySupportsOpenDirExternally,  // method
    METH_NOARGS,                               // flags

    "supports_open_dir_externally() -> bool\n"
    "\n"
    "Return whether current app/platform supports opening dirs externally.\n"
    "\n"
    "(Via the Mac Finder, Windows Explorer, etc.)\n"
    "\n"
    ":meta private:",
};

// -------------------------- open_dir_externally ------------------------------

static auto PyOpenDirExternally(PyObject* self, PyObject* args,
                                PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  char* path = nullptr;
  static const char* kwlist[] = {"path", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &path)) {
    return nullptr;
  }
  g_base->platform->OpenDirExternally(path);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyOpenDirExternallyDef = {
    "open_dir_externally",             // name
    (PyCFunction)PyOpenDirExternally,  // method
    METH_VARARGS | METH_KEYWORDS,      // flags

    "open_dir_externally(path: str) -> None\n"
    "\n"
    "Open the provided dir in the default external app.\n"
    "\n"
    ":meta private:",
};

// ----------------------------- fatal_error -----------------------------------

static auto PyFatalError(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* message;
  static const char* kwlist[] = {"message", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &message)) {
    return nullptr;
  }
  FatalError(message);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyFatalErrorDef = {
    "fatal_error",                 // name
    (PyCFunction)PyFatalError,     // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "fatal_error(message: str) -> None\n"
    "\n"
    "Trigger a fatal error. Use this in situations where it is not possible\n"
    "for the engine to continue on in a useful way. This can sometimes\n"
    "help provide more clear information at the exact source of a problem\n"
    "as compared to raising an :class:`Exception`. In the vast majority of\n"
    "cases, however, exceptions should be preferred.",
};

// ------------------------- dev_console_add_button ----------------------------

static auto PyDevConsoleAddButton(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  const char* label;
  float x;
  float y;
  float width;
  float height;
  PyObject* call;
  const char* h_anchor;
  float label_scale;
  float corner_radius;
  const char* style;
  int disabled;
  int sound;
  if (!PyArg_ParseTuple(args, "sffffOsffspp", &label, &x, &y, &width, &height,
                        &call, &h_anchor, &label_scale, &corner_radius, &style,
                        &disabled, &sound)) {
    return nullptr;
  }
  dev_console->AddButton(label, x, y, width, height, call, h_anchor,
                         label_scale, corner_radius, style, disabled, sound);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleAddButtonDef = {
    "dev_console_add_button",            // name
    (PyCFunction)PyDevConsoleAddButton,  // method
    METH_VARARGS,                        // flags

    "dev_console_add_button(\n"
    "  label: str,\n"
    "  x: float,\n"
    "  y: float,\n"
    "  width: float,\n"
    "  height: float,\n"
    "  call: Callable[[], Any] | None,\n"
    "  h_anchor: str,\n"
    "  label_scale: float,\n"
    "  corner_radius: float,\n"
    "  style: str,\n"
    "  disabled: bool,\n"
    "  sound: bool,\n"
    ") -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------- dev_console_add_text ------------------------------

static auto PyDevConsoleAddText(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  const char* text;
  float x;
  float y;
  const char* h_anchor;
  const char* h_align;
  const char* v_align;
  const char* style_str;
  float scale;
  if (!PyArg_ParseTuple(args, "sffsssfs", &text, &x, &y, &h_anchor, &h_align,
                        &v_align, &scale, &style_str)) {
    return nullptr;
  }
  dev_console->AddText(text, x, y, h_anchor, h_align, v_align, scale,
                       style_str);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleAddTextDef = {
    "dev_console_add_text",            // name
    (PyCFunction)PyDevConsoleAddText,  // method
    METH_VARARGS,                      // flags

    "dev_console_add_text(\n"
    "  text: str,\n"
    "  x: float,\n"
    "  y: float,\n"
    "  h_anchor: str,\n"
    "  h_align: str,\n"
    "  v_align: str,\n"
    "  scale: float,\n"
    "  style: str,\n"
    ") -> None\n"
    "\n"
    ":meta private:",
};

// -------------------- dev_console_add_python_terminal ------------------------

static auto PyDevConsoleAddPythonTerminal(PyObject* self, PyObject* args)
    -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  if (!PyArg_ParseTuple(args, "")) {
    return nullptr;
  }
  dev_console->AddPythonTerminal();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleAddPythonTerminalDef = {
    "dev_console_add_python_terminal",           // name
    (PyCFunction)PyDevConsoleAddPythonTerminal,  // method
    METH_VARARGS,                                // flags

    "dev_console_add_python_terminal() -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------ dev_console_tab_width ------------------------------

static auto PyDevConsoleTabWidth(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  return PyFloat_FromDouble(dev_console->Width());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleTabWidthDef = {
    "dev_console_tab_width",            // name
    (PyCFunction)PyDevConsoleTabWidth,  // method
    METH_NOARGS,                        // flags

    "dev_console_tab_width() -> float\n"
    "\n"
    ":meta private:",
};

// ------------------------ dev_console_tab_height -----------------------------

static auto PyDevConsoleTabHeight(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  return PyFloat_FromDouble(dev_console->Height());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleTabHeightDef = {
    "dev_console_tab_height",            // name
    (PyCFunction)PyDevConsoleTabHeight,  // method
    METH_NOARGS,                         // flags

    "dev_console_tab_height() -> float\n"
    "\n"
    ":meta private:",
};

// ----------------------- dev_console_base_scale ------------------------------

static auto PyDevConsoleBaseScale(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  return PyFloat_FromDouble(dev_console->BaseScale());
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleBaseScaleDef = {
    "dev_console_base_scale",            // name
    (PyCFunction)PyDevConsoleBaseScale,  // method
    METH_NOARGS,                         // flags

    "dev_console_base_scale() -> float\n"
    "\n"
    ":meta private:",
};

// -------------------- dev_console_request_refresh ----------------------------

static auto PyDevConsoleRequestRefresh(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  auto* dev_console = g_base->ui->dev_console();
  BA_PRECONDITION(dev_console);
  BA_PRECONDITION(dev_console->IsActive());
  dev_console->RequestRefresh();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDevConsoleRequestRefreshDef = {
    "dev_console_request_refresh",            // name
    (PyCFunction)PyDevConsoleRequestRefresh,  // method
    METH_NOARGS,                              // flags

    "dev_console_request_refresh() -> None\n"
    "\n"
    ":meta private:",
};

// -------------------------- asset_loads_allowed ------------------------------

static auto PyAssetLoadsAllowed(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->assets->asset_loads_allowed()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyAssetLoadsAllowedDef = {
    "asset_loads_allowed",             // name
    (PyCFunction)PyAssetLoadsAllowed,  // method
    METH_NOARGS,                       // flags

    "asset_loads_allowed() -> bool\n"
    "\n"
    ":meta private:",
};

// -------------------- using_google_play_game_services ------------------------

static auto PyUsingGooglePlayGameServices(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_buildconfig.use_google_play_game_services()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyUsingGooglePlayGameServicesDef = {
    "using_google_play_game_services",           // name
    (PyCFunction)PyUsingGooglePlayGameServices,  // method
    METH_NOARGS,                                 // flags

    "using_google_play_game_services() -> bool\n"
    "\n"
    ":meta private:",
};

// ---------------------------- using_game_center ------------------------------

static auto PyUsingGameCenter(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_buildconfig.use_game_center()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyUsingGameCenterDef = {
    "using_game_center",             // name
    (PyCFunction)PyUsingGameCenter,  // method
    METH_NOARGS,                     // flags

    "using_game_center() -> bool\n"
    "\n"
    ":meta private:",
};

// --------------------- native_review_request_supported -----------------------

static auto PyNativeReviewRequestSupported(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->app_adapter->NativeReviewRequestSupported()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyNativeReviewRequestSupportedDef = {
    "native_review_request_supported",            // name
    (PyCFunction)PyNativeReviewRequestSupported,  // method
    METH_NOARGS,                                  // flags

    "native_review_request_supported() -> bool\n"
    "\n"
    ":meta private:",
};

// ---------------------- ad_privacy_options_required --------------------------

static auto PyAdPrivacyOptionsRequired(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->platform->AdPrivacyOptionsRequired()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyAdPrivacyOptionsRequiredDef = {
    "ad_privacy_options_required",            // name
    (PyCFunction)PyAdPrivacyOptionsRequired,  // method
    METH_NOARGS,                              // flags

    "ad_privacy_options_required() -> bool\n"
    "\n"
    "Return whether to offer a way to revisit ad privacy choices.\n"
    "\n"
    "True only where an ad consent SDK says the user's region requires\n"
    "it (the EEA, for example). Can turn true a moment after launch,\n"
    "once the SDK has checked in.\n"
    "\n"
    ":meta private:",
};

// ------------------------ show_ad_privacy_options ----------------------------

static auto PyShowAdPrivacyOptions(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  g_base->platform->ShowAdPrivacyOptions();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyShowAdPrivacyOptionsDef = {
    "show_ad_privacy_options",            // name
    (PyCFunction)PyShowAdPrivacyOptions,  // method
    METH_NOARGS,                          // flags

    "show_ad_privacy_options() -> None\n"
    "\n"
    "Show the ad consent SDK's privacy options form.\n"
    "\n"
    "Only call this when ad_privacy_options_required() returns True.\n"
    "\n"
    ":meta private:",
};

// ------------------------ device_haptics_supported ---------------------------

static auto PyDeviceHapticsSupported(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  if (g_base->app_adapter->DeviceFeedbackSupported()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDeviceHapticsSupportedDef = {
    "device_haptics_supported",             // name
    (PyCFunction)PyDeviceHapticsSupported,  // method
    METH_NOARGS,                            // flags

    "device_haptics_supported() -> bool\n"
    "\n"
    "Return whether the device we are running on can play haptics.\n"
    "\n"
    "This is about the device itself (a phone's vibrator); controllers\n"
    "are a separate matter.\n"
    "\n"
    ":meta private:",
};

// -------------------------- native_review_request ----------------------------

static auto PyNativeReviewRequest(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  g_base->app_adapter->NativeReviewRequest();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyNativeReviewRequestDef = {
    "native_review_request",             // name
    (PyCFunction)PyNativeReviewRequest,  // method
    METH_NOARGS,                         // flags

    "native_review_request() -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------------- temp_testing --------------------------------

static auto PyTempTesting(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  std::string devstr = g_core->platform->GetDeviceName() + " "
                       + g_core->platform->GetOSVersionString();
  if (devstr == "samsung SM-N950F 7.1.1") {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyTempTestingDef = {
    "temp_testing",              // name
    (PyCFunction)PyTempTesting,  // method
    METH_NOARGS,                 // flags

    "temp_testing() -> bool\n"
    "\n"
    ":meta private:",
};

// ------------------------- open_file_externally ------------------------------

static auto PyOpenFileExternally(PyObject* self, PyObject* args,
                                 PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  char* path = nullptr;
  static const char* kwlist[] = {"path", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &path)) {
    return nullptr;
  }
  g_base->platform->OpenFileExternally(path);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyOpenFileExternallyDef = {
    "open_file_externally",             // name
    (PyCFunction)PyOpenFileExternally,  // method
    METH_VARARGS | METH_KEYWORDS,       // flags

    "open_file_externally(path: str) -> None\n"
    "\n"
    "Open the provided file in the default external app.\n"
    "\n"
    ":meta private:",
};

// --------------------------- get_input_idle_time -----------------------------

static auto PyGetInputIdleTime(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());
  return PyFloat_FromDouble(0.001 * g_base->input->input_idle_time());

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetInputIdleTimeDef = {
    "get_input_idle_time",            // name
    (PyCFunction)PyGetInputIdleTime,  // method
    METH_NOARGS,                      // flags

    "get_input_idle_time() -> float\n"
    "\n"
    "Return seconds since any local input occurred (touch, keypress, etc.).\n"
    "\n"
    ":meta private:",
};

// ------------------ get_draw_virtual_safe_area_bounds ------------------------

static auto PyGetDrawVirtualSafeAreaBounds(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());
  if (g_base->graphics->draw_virtual_safe_area_bounds()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetDrawVirtualSafeAreaBoundsDef = {
    "get_draw_virtual_safe_area_bounds",          // name
    (PyCFunction)PyGetDrawVirtualSafeAreaBounds,  // method
    METH_NOARGS,                                  // flags

    "get_draw_virtual_safe_area_bounds() -> bool\n"
    "\n"
    ":meta private:",
};

// --------------------- virtual_bounds_calc_probe -----------------------------

static auto PyVirtualBoundsCalcProbe(PyObject* self, PyObject* args,
                                     PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  PyObject* render_obj;
  double res_x;
  double res_y;
  double inset_l = 0.0;
  double inset_r = 0.0;
  double inset_b = 0.0;
  double inset_t = 0.0;
  double bleed = 0.0;
  static const char* kwlist[] = {"render_rect", "res_x",   "res_y",
                                 "inset_l",     "inset_r", "inset_b",
                                 "inset_t",     "bleed",   nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "Odd|ddddd", const_cast<char**>(kwlist), &render_obj,
          &res_x, &res_y, &inset_l, &inset_r, &inset_b, &inset_t, &bleed)) {
    return nullptr;
  }
  auto vals = Python::GetFloats(render_obj);
  if (vals.size() != 4) {
    throw Exception("Expected 4 rect values (l, b, r, t).", PyExcType::kValue);
  }
  Rect out = Graphics::CalcVirtualBoundsRect(
      Rect{vals[0], vals[1], vals[2], vals[3]}, static_cast<float>(res_x),
      static_cast<float>(res_y), static_cast<float>(inset_l),
      static_cast<float>(inset_r), static_cast<float>(inset_b),
      static_cast<float>(inset_t), static_cast<float>(bleed));
  return Py_BuildValue("(ffff)", out.l, out.b, out.r, out.t);

  BA_PYTHON_CATCH;
}

static PyMethodDef PyVirtualBoundsCalcProbeDef = {
    "virtual_bounds_calc_probe",            // name
    (PyCFunction)PyVirtualBoundsCalcProbe,  // method
    METH_VARARGS | METH_KEYWORDS,           // flags

    "virtual_bounds_calc_probe(render_rect: Sequence[float], res_x: float,\n"
    "  res_y: float, inset_l: float = 0.0, inset_r: float = 0.0,\n"
    "  inset_b: float = 0.0, inset_t: float = 0.0, bleed: float = 0.0)"
    " -> tuple[float, float, float, float]\n"
    "\n"
    ":meta private:",
};

// ------------------ virtual_bounds_max_margins_probe -------------------------

static auto PyVirtualBoundsMaxMarginsProbe(PyObject* self, PyObject* args,
                                           PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  PyObject* render_obj;
  double base_res_x;
  double base_res_y;
  double margin_x;
  double margin_y;
  static const char* kwlist[] = {"render_rect", "base_res_x", "base_res_y",
                                 "margin_x",    "margin_y",   nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "Odddd", const_cast<char**>(kwlist), &render_obj,
          &base_res_x, &base_res_y, &margin_x, &margin_y)) {
    return nullptr;
  }
  auto vals = Python::GetFloats(render_obj);
  if (vals.size() != 4) {
    throw Exception("Expected 4 rect values (l, b, r, t).", PyExcType::kValue);
  }
  Rect out = Graphics::CalcMaxMarginsVirtualBoundsRect(
      Rect{vals[0], vals[1], vals[2], vals[3]}, static_cast<float>(base_res_x),
      static_cast<float>(base_res_y), static_cast<float>(margin_x),
      static_cast<float>(margin_y));
  return Py_BuildValue("(ffff)", out.l, out.b, out.r, out.t);

  BA_PYTHON_CATCH;
}

static PyMethodDef PyVirtualBoundsMaxMarginsProbeDef = {
    "virtual_bounds_max_margins_probe",           // name
    (PyCFunction)PyVirtualBoundsMaxMarginsProbe,  // method
    METH_VARARGS | METH_KEYWORDS,                 // flags

    "virtual_bounds_max_margins_probe(render_rect: Sequence[float],\n"
    "  base_res_x: float, base_res_y: float, margin_x: float,\n"
    "  margin_y: float) -> tuple[float, float, float, float]\n"
    "\n"
    ":meta private:",
};

// ---------------------- screen_insets_blend_probe ----------------------------

static auto PyScreenInsetsBlendProbe(PyObject* self, PyObject* args,
                                     PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  PyObject* os_obj;
  PyObject* max_obj;
  double amount;
  static const char* kwlist[] = {"os_bounds", "max_bounds", "amount", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "OOd",
                                   const_cast<char**>(kwlist), &os_obj,
                                   &max_obj, &amount)) {
    return nullptr;
  }
  auto rect_from = [](PyObject* obj) -> Rect {
    auto vals = Python::GetFloats(obj);
    if (vals.size() != 4) {
      throw Exception("Expected 4 rect values (l, b, r, t).",
                      PyExcType::kValue);
    }
    return Rect{vals[0], vals[1], vals[2], vals[3]};
  };
  Rect out = Graphics::BlendScreenInsetsRect(
      rect_from(os_obj), rect_from(max_obj), static_cast<float>(amount));
  return Py_BuildValue("(ffff)", out.l, out.b, out.r, out.t);

  BA_PYTHON_CATCH;
}

static PyMethodDef PyScreenInsetsBlendProbeDef = {
    "screen_insets_blend_probe",            // name
    (PyCFunction)PyScreenInsetsBlendProbe,  // method
    METH_VARARGS | METH_KEYWORDS,           // flags

    "screen_insets_blend_probe(os_bounds: Sequence[float],\n"
    "  max_bounds: Sequence[float], amount: float)"
    " -> tuple[float, float, float, float]\n"
    "\n"
    ":meta private:",
};

// -------------------- virtual_bounds_project_probe ---------------------------

static auto PyVirtualBoundsProjectProbe(PyObject* self, PyObject* args,
                                        PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  PyObject* render_obj;
  PyObject* bounds_obj;
  PyObject* points_obj;
  double fov_y = 60.0;
  double near_val = 4.0;
  double far_val = 1000.0;
  static const char* kwlist[] = {"render_rect", "bounds_rect", "points",
                                 "fov_y",       "near_val",    "far_val",
                                 nullptr};
  if (!PyArg_ParseTupleAndKeywords(
          args, keywds, "OOO|ddd", const_cast<char**>(kwlist), &render_obj,
          &bounds_obj, &points_obj, &fov_y, &near_val, &far_val)) {
    return nullptr;
  }

  auto rect_from = [](PyObject* obj) -> Rect {
    auto vals = Python::GetFloats(obj);
    if (vals.size() != 4) {
      throw Exception("Expected 4 rect values (l, b, r, t).",
                      PyExcType::kValue);
    }
    return Rect{vals[0], vals[1], vals[2], vals[3]};
  };
  Rect render_rect = rect_from(render_obj);
  Rect bounds_rect = rect_from(bounds_obj);

  // Compose for the bounds: symmetric frustum at the bounds' aspect,
  // exactly as the aspect-derived branch of RenderPass::SetFrustum
  // does.
  float aspect = bounds_rect.height() > 0.0f
                     ? bounds_rect.width() / bounds_rect.height()
                     : 1.0f;
  float y = static_cast<float>(near_val
                               * tan((fov_y / 2.0) * 3.14159265358979 / 180.0));
  float x = y * aspect;
  float l = x;
  float r = x;
  float b = y;
  float t = y;

  // ..then extend out to the render rect. Same function the renderer
  // uses, so this cannot drift from what actually gets drawn.
  Graphics::ExtendFrustumToRenderRect(render_rect, bounds_rect, &l, &r, &b, &t);
  Matrix44f proj = Matrix44fFrustum(-l, r, -b, t, static_cast<float>(near_val),
                                    static_cast<float>(far_val));

  // Project each eye-space point and map to window pixels through the
  // render rect, which is what the viewport is set to.
  PyObject* out = PyList_New(0);
  PyObject* pts_fast = PySequence_Fast(points_obj, "Expected a sequence.");
  if (pts_fast == nullptr) {
    Py_DECREF(out);
    return nullptr;
  }
  Py_ssize_t npts = PySequence_Fast_GET_SIZE(pts_fast);
  for (Py_ssize_t i = 0; i < npts; ++i) {
    auto pt = Python::GetFloats(PySequence_Fast_GET_ITEM(pts_fast, i));
    if (pt.size() != 3) {
      Py_DECREF(pts_fast);
      Py_DECREF(out);
      throw Exception("Expected 3 values per point.", PyExcType::kValue);
    }
    float px_clip =
        pt[0] * proj.m[0] + pt[1] * proj.m[4] + pt[2] * proj.m[8] + proj.m[12];
    float py_clip =
        pt[0] * proj.m[1] + pt[1] * proj.m[5] + pt[2] * proj.m[9] + proj.m[13];
    float w_clip =
        pt[0] * proj.m[3] + pt[1] * proj.m[7] + pt[2] * proj.m[11] + proj.m[15];
    if (w_clip == 0.0f) {
      Py_DECREF(pts_fast);
      Py_DECREF(out);
      throw Exception("Degenerate projection for point.", PyExcType::kValue);
    }
    float px =
        render_rect.l + (px_clip / w_clip * 0.5f + 0.5f) * render_rect.width();
    float py =
        render_rect.b + (py_clip / w_clip * 0.5f + 0.5f) * render_rect.height();
    PyObject* pair = Py_BuildValue("(ff)", px, py);
    PyList_Append(out, pair);
    Py_DECREF(pair);
  }
  Py_DECREF(pts_fast);
  return out;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyVirtualBoundsProjectProbeDef = {
    "virtual_bounds_project_probe",            // name
    (PyCFunction)PyVirtualBoundsProjectProbe,  // method
    METH_VARARGS | METH_KEYWORDS,              // flags

    "virtual_bounds_project_probe(render_rect: Sequence[float],\n"
    "  bounds_rect: Sequence[float], points: Sequence[Sequence[float]],\n"
    "  fov_y: float = 60.0, near_val: float = 4.0,\n"
    "  far_val: float = 1000.0) -> list[tuple[float, float]]\n"
    "\n"
    ":meta private:",
};

// ---------------------- get_draw_virtual_bounds ------------------------------

static auto PyGetDrawVirtualBounds(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());
  if (g_base->graphics->draw_virtual_bounds()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetDrawVirtualBoundsDef = {
    "get_draw_virtual_bounds",            // name
    (PyCFunction)PyGetDrawVirtualBounds,  // method
    METH_NOARGS,                          // flags

    "get_draw_virtual_bounds() -> bool\n"
    "\n"
    ":meta private:",
};

// ---------------------- set_draw_virtual_bounds ------------------------------

static auto PySetDrawVirtualBounds(PyObject* self, PyObject* args,
                                   PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  int value;
  static const char* kwlist[] = {"value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "p",
                                   const_cast<char**>(kwlist), &value)) {
    return nullptr;
  }

  g_base->graphics->set_draw_virtual_bounds(value);
  Py_RETURN_NONE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PySetDrawVirtualBoundsDef = {
    "set_draw_virtual_bounds",            // name
    (PyCFunction)PySetDrawVirtualBounds,  // method
    METH_VARARGS | METH_KEYWORDS,         // flags

    "set_draw_virtual_bounds(value: bool) -> None\n"
    "\n"
    ":meta private:",
};

// -------------------------- get_debug_bounds ---------------------------------

static auto DebugBoundsTypeArg_(const char* kind) -> DebugBoundsType {
  auto type = Graphics::DebugBoundsTypeFromName(kind);
  if (!type) {
    throw Exception(std::string("Unknown debug-bounds kind '") + kind + "'.",
                    PyExcType::kValue);
  }
  return *type;
}

static auto PyGetDebugBounds(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  const char* kind;
  static const char* kwlist[] = {"kind", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "s",
                                   const_cast<char**>(kwlist), &kind)) {
    return nullptr;
  }
  if (g_base->graphics->debug_bounds(DebugBoundsTypeArg_(kind))) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetDebugBoundsDef = {
    "get_debug_bounds",             // name
    (PyCFunction)PyGetDebugBounds,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "get_debug_bounds(kind: str) -> bool\n"
    "\n"
    "Return whether bounds of a kind of thing are being outlined.\n"
    "\n"
    "See :func:`set_debug_bounds`.\n"
    "\n"
    ":meta private:",
};

// -------------------------- set_debug_bounds ---------------------------------

static auto PySetDebugBounds(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  const char* kind;
  int value;
  static const char* kwlist[] = {"kind", "value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "sp",
                                   const_cast<char**>(kwlist), &kind, &value)) {
    return nullptr;
  }
  g_base->graphics->set_debug_bounds(DebugBoundsTypeArg_(kind), value);
  Py_RETURN_NONE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PySetDebugBoundsDef = {
    "set_debug_bounds",             // name
    (PyCFunction)PySetDebugBounds,  // method
    METH_VARARGS | METH_KEYWORDS,   // flags

    "set_debug_bounds(kind: str, value: bool) -> None\n"
    "\n"
    "Outline the bounds of a kind of thing on screen, for checking layout.\n"
    "\n"
    "The dev console's UI tab has a button for each kind. Kinds:\n"
    "``'name_depictions'``, ``'image_depictions'`` and\n"
    "``'character_icon_depictions'`` (each such depiction's whole box in\n"
    "red and the part of it the depiction takes up in green),\n"
    "``'text'`` (every glyph quad of all text filled translucent red),\n"
    "and ``'containers'`` (the bounds of every container drawing a window\n"
    "backing, in red; for clean-layout containers exactly the backing's\n"
    "known-opaque area).\n"
    "Not saved; off at launch.\n"
    "\n"
    ":meta private:",
};

// --------------------------- get_debug_draw ---------------------------------

static auto PyGetDebugDraw(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());
  if (g_base->graphics->debug_draw()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetDebugDrawDef = {
    "get_debug_draw",             // name
    (PyCFunction)PyGetDebugDraw,  // method
    METH_NOARGS,                  // flags

    "get_debug_draw() -> bool\n"
    "\n"
    ":meta private:",
};

// --------------------------- set_debug_draw ---------------------------------

static auto PySetDebugDraw(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  int value;
  static const char* kwlist[] = {"value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "p",
                                   const_cast<char**>(kwlist), &value)) {
    return nullptr;
  }

  g_base->graphics->set_debug_draw(value);
  Py_RETURN_NONE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PySetDebugDrawDef = {
    "set_debug_draw",              // name
    (PyCFunction)PySetDebugDraw,   // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "set_debug_draw(value: bool) -> None\n"
    "\n"
    "Enable/disable engine debug drawing (the same thing F10 toggles).\n"
    "\n"
    ":meta private:",
};

// ---------------- get_force_max_virtual_bounds_margins -----------------------

static auto PyGetForceMaxVirtualBoundsMargins(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  if (g_base->graphics->force_max_virtual_bounds_margins()) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetForceMaxVirtualBoundsMarginsDef = {
    "get_force_max_virtual_bounds_margins",          // name
    (PyCFunction)PyGetForceMaxVirtualBoundsMargins,  // method
    METH_NOARGS,                                     // flags

    "get_force_max_virtual_bounds_margins() -> bool\n"
    "\n"
    ":meta private:",
};

// ---------------- set_force_max_virtual_bounds_margins -----------------------

static auto PySetForceMaxVirtualBoundsMargins(PyObject* self, PyObject* args,
                                              PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  int value;
  static const char* kwlist[] = {"value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "p",
                                   const_cast<char**>(kwlist), &value)) {
    return nullptr;
  }

  g_base->graphics->SetForceMaxVirtualBoundsMargins(value);
  Py_RETURN_NONE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PySetForceMaxVirtualBoundsMarginsDef = {
    "set_force_max_virtual_bounds_margins",          // name
    (PyCFunction)PySetForceMaxVirtualBoundsMargins,  // method
    METH_VARARGS | METH_KEYWORDS,                    // flags

    "set_force_max_virtual_bounds_margins(value: bool) -> None\n"
    "\n"
    ":meta private:",
};

// -------------------------- get_initial_app_config ---------------------------

static auto PyGetInitialAppConfig(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  return g_core->HandOverInitialAppConfig();

  BA_PYTHON_CATCH;
}

static PyMethodDef PyGetInitialAppConfigDef = {
    "get_initial_app_config",            // name
    (PyCFunction)PyGetInitialAppConfig,  // method
    METH_NOARGS,                         // flags

    "get_initial_app_config() -> dict\n"
    "\n"
    ":meta private:",
};

// ------------------ set_draw_virtual_safe_area_bounds ------------------------

static auto PySetDrawVirtualSafeAreaBounds(PyObject* self, PyObject* args,
                                           PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;

  BA_PRECONDITION(g_base->InLogicThread());

  int value;
  static const char* kwlist[] = {"value", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "p",
                                   const_cast<char**>(kwlist), &value)) {
    return nullptr;
  }

  g_base->graphics->set_draw_virtual_safe_area_bounds(value);
  Py_RETURN_NONE;

  BA_PYTHON_CATCH;
}

static PyMethodDef PySetDrawVirtualSafeAreaBoundsDef = {
    "set_draw_virtual_safe_area_bounds",          // name
    (PyCFunction)PySetDrawVirtualSafeAreaBounds,  // method
    METH_VARARGS | METH_KEYWORDS,                 // flags

    "set_draw_virtual_safe_area_bounds(value: bool) -> None\n"
    "\n"
    ":meta private:",
};

// ------------------------------- menu_press ----------------------------------

static auto PyMenuPress(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  // Our C++ call needs to happen in the logic thread, but we can be called
  // from anywhere.
  g_base->logic->event_loop()->PushCall([] {
    g_base->ui->MenuPress(g_base->input->GetFuzzyInputDeviceForMenuButton());
  });

  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyMenuPressDef = {
    "menu_press",              // name
    (PyCFunction)PyMenuPress,  // method
    METH_NOARGS,               // flags

    "menu_press() -> None\n"
    "\n"
    ":meta private:",
};

// ---------------------------- request_main_ui --------------------------------

static auto PyRequestMainUI(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  // Our C++ call needs to happen in the logic thread, but we can be called
  // from anywhere.
  g_base->logic->event_loop()->PushCall([] {
    g_base->ui->RequestMainUI(
        g_base->input->GetFuzzyInputDeviceForMenuButton());
  });

  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyRequestMainUIDef = {
    "request_main_ui",             // name
    (PyCFunction)PyRequestMainUI,  // method
    METH_NOARGS,                   // flags

    "request_main_ui() -> None\n"
    "\n"
    "High level call to request a main ui if it is not already open.\n"
    "\n"
    "Can be called from any thread.",
};

// ---------------------------- set_app_config ---------------------------------

static auto PySetAppConfig(PyObject* self, PyObject* args) -> PyObject* {
  BA_PYTHON_TRY;
  PyObject* config_obj;
  if (!PyArg_ParseTuple(args, "O", &config_obj)) {
    return nullptr;
  }
  BA_PRECONDITION(PyDict_Check(config_obj));
  g_base->python->SetConfig(config_obj);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySetAppConfigDef = {
    "set_app_config",  // name
    PySetAppConfig,    // method
    METH_VARARGS,      // flags

    "set_app_config(config: dict) -> None\n"
    "\n"
    ":meta private:",
};

// --------------------- update_internal_logger_levels -------------------------

static auto PyUpdateInternalLoggerLevels(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;
  g_core->logging->UpdateInternalLoggerLevels();
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyUpdateInternalLoggerLevelsDef = {
    "update_internal_logger_levels",            // name
    (PyCFunction)PyUpdateInternalLoggerLevels,  // method
    METH_NOARGS,                                // flags

    "update_internal_logger_levels() -> None\n"
    "\n"
    "Update the native layer to re-cache Python logger levels.\n"
    "\n"
    "The native layer caches logger levels so it can efficiently\n"
    "avoid making Python log calls for disabled logger levels. If any\n"
    "logger levels are changed at runtime, call this method after to\n"
    "instruct the native layer to regenerate its cache so the change\n"
    "is properly reflected in logs originating from the native layer.\n"
    "\n"
    ":meta private:"};

// ----------------------------- reload_hooks ---------------------------------

static auto PyReloadHooks(PyObject* self) -> PyObject* {
  BA_PYTHON_TRY;

  g_base->python->ReloadHooks();

  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyReloadHooksDef = {
    "reload_hooks",              // name
    (PyCFunction)PyReloadHooks,  // method
    METH_NOARGS,                 // flags

    "reload_hooks() -> None\n"
    "\n"
    "Reload functions and other objects held by the native layer.\n"
    "Call this if you replace things in a hooks module to get the\n"
    "native layer to see your changes.",
};

// ------------------------ debug_simulate_suspend -----------------------------

static auto PyDebugSimulateSuspend(PyObject* self, PyObject* args,
                                   PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  double duration;
  static const char* kwlist[] = {"duration", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "d",
                                   const_cast<char**>(kwlist), &duration)) {
    return nullptr;
  }
  g_base->DebugSimulateSuspend(duration);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyDebugSimulateSuspendDef = {
    "debug_simulate_suspend",             // name
    (PyCFunction)PyDebugSimulateSuspend,  // method
    METH_VARARGS | METH_KEYWORDS,         // flags

    "debug_simulate_suspend(duration: float) -> None\n"
    "\n"
    "(internal)\n"
    "\n"
    "Simulate a mobile app being backgrounded for ``duration`` seconds.\n"
    "\n"
    "Developer builds that run their own main loop (SDL and headless)\n"
    "only. Runs the normal deactivate and suspend sequence, freezes the\n"
    "process (Python threads included) for the duration, then resumes.\n"
    "Returns immediately; the suspend begins shortly after.",
};

// ---------------------------- verify_ed25519 ---------------------------------

static auto PyVerifyEd25519(PyObject* self, PyObject* args, PyObject* keywds)
    -> PyObject* {
  BA_PYTHON_TRY;
  const char* public_key;
  Py_ssize_t public_key_len;
  const char* signature;
  Py_ssize_t signature_len;
  const char* message;
  Py_ssize_t message_len;
  static const char* kwlist[] = {"public_key", "signature", "message", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "y#y#y#",
                                   const_cast<char**>(kwlist), &public_key,
                                   &public_key_len, &signature, &signature_len,
                                   &message, &message_len)) {
    return nullptr;
  }
  if (public_key_len != 32) {
    PyErr_SetString(PyExc_ValueError, "public_key must be exactly 32 bytes");
    return nullptr;
  }
  if (signature_len != 64) {
    PyErr_SetString(PyExc_ValueError, "signature must be exactly 64 bytes");
    return nullptr;
  }
  int result =
      crypto_ed25519_check(reinterpret_cast<const uint8_t*>(signature),
                           reinterpret_cast<const uint8_t*>(public_key),
                           reinterpret_cast<const uint8_t*>(message),
                           static_cast<size_t>(message_len));
  if (result == 0) {
    Py_RETURN_TRUE;
  }
  Py_RETURN_FALSE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PyVerifyEd25519Def = {
    "verify_ed25519",              // name
    (PyCFunction)PyVerifyEd25519,  // method
    METH_VARARGS | METH_KEYWORDS,  // flags

    "verify_ed25519(public_key: bytes, signature: bytes,\n"
    "  message: bytes) -> bool\n"
    "\n"
    "Verify an Ed25519 signature (RFC 8032).\n"
    "\n"
    "``public_key`` must be exactly 32 bytes and ``signature`` exactly\n"
    "64 bytes; ``message`` may be any length. Returns ``True`` when\n"
    "the signature is valid for this key and message, ``False``\n"
    "otherwise. Backed by Monocypher's SHA-512 variant so signatures\n"
    "produced by any RFC-8032-compliant signer (e.g. OpenSSL, the\n"
    "Python ``cryptography`` package) verify correctly.",
};

// --------------------------- simpledialog_create -----------------------------

static auto PySimpleDialogCreate(PyObject* self, PyObject* args,
                                 PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  int id = g_base->ui->CreateSimpleDialog();
  return PyLong_FromLong(id);
  BA_PYTHON_CATCH;
}

static PyMethodDef PySimpleDialogCreateDef = {
    "simpledialog_create",              // name
    (PyCFunction)PySimpleDialogCreate,  // method
    METH_NOARGS,                        // flags

    "simpledialog_create() -> int\n"
    "\n"
    "Create a SimpleDialog and return its id.\n"
    "\n"
    ":meta private:",
};

// --------------------------- simpledialog_update -----------------------------

static auto PySimpleDialogUpdate(PyObject* self, PyObject* args,
                                 PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  int dialog_id;
  const char* title;
  const char* message;
  float progress;
  const char* button_label;
  int cancel_activates_button;
  static const char* kwlist[] = {"dialog_id",    "title",
                                 "message",      "progress",
                                 "button_label", "cancel_activates_button",
                                 nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "issfsp",
                                   const_cast<char**>(kwlist), &dialog_id,
                                   &title, &message, &progress, &button_label,
                                   &cancel_activates_button)) {
    return nullptr;
  }
  g_base->ui->SetSimpleDialogState(dialog_id, title, message, progress,
                                   button_label, cancel_activates_button != 0);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySimpleDialogUpdateDef = {
    "simpledialog_update",              // name
    (PyCFunction)PySimpleDialogUpdate,  // method
    METH_VARARGS | METH_KEYWORDS,       // flags

    "simpledialog_update(dialog_id: int, title: str, message: str,\n"
    "  progress: float, button_label: str,\n"
    "  cancel_activates_button: bool) -> None\n"
    "\n"
    "Set a SimpleDialog's full visible state. A negative ``progress``\n"
    "hides the bar; an empty ``button_label`` hides the button;\n"
    "``cancel_activates_button`` lets cancel-type input fire the button.\n"
    "\n"
    ":meta private:",
};

// --------------------------- simpledialog_dismiss ----------------------------

static auto PySimpleDialogDismiss(PyObject* self, PyObject* args,
                                  PyObject* keywds) -> PyObject* {
  BA_PYTHON_TRY;
  BA_PRECONDITION(g_base->InLogicThread());
  int dialog_id;
  static const char* kwlist[] = {"dialog_id", nullptr};
  if (!PyArg_ParseTupleAndKeywords(args, keywds, "i",
                                   const_cast<char**>(kwlist), &dialog_id)) {
    return nullptr;
  }
  g_base->ui->DismissSimpleDialog(dialog_id);
  Py_RETURN_NONE;
  BA_PYTHON_CATCH;
}

static PyMethodDef PySimpleDialogDismissDef = {
    "simpledialog_dismiss",              // name
    (PyCFunction)PySimpleDialogDismiss,  // method
    METH_VARARGS | METH_KEYWORDS,        // flags

    "simpledialog_dismiss(dialog_id: int) -> None\n"
    "\n"
    "Dismiss (remove) a SimpleDialog.\n"
    "\n"
    ":meta private:",
};

// -----------------------------------------------------------------------------

auto PythonMoethodsBase3::GetMethods() -> std::vector<PyMethodDef> {
  return {
      PyClipboardIsSupportedDef,
      PyClipboardHasTextDef,
      PyClipboardSetTextDef,
      PyClipboardGetTextDef,
      PyClipboardGetTextAsyncDef,
      PyDoOnceDef,
      PyVerifyEd25519Def,
      PyGetAppDef,
      PyAndroidGetExternalFilesDirDef,
      PyReloadLanguageDef,
      PyGetResourceDef,
      PyTranslateDef,
      PySetAnalyticsScreenDef,
      PyLoginAdapterGetSignInTokenDef,
      PyLoginAdapterBackEndActiveChangeDef,
      PySubmitAnalyticsCountsDef,
      PyIncrementAnalyticsCountRawDef,
      PyIncrementAnalyticsCountRaw2Def,
      PyIncrementAnalyticsCountDef,
      PySetPlatformMiscReadValsDef,
      PyResolveAppConfigValueDef,
      PyGetAppConfigDefaultValueDef,
      PyAppConfigGetBuiltinKeysDef,
      PyGetReplaysDirDef,
      PyPrintLoadInfoDef,
      PyPrintContextDef,
      PyDebugPrintPyErrDef,
      PyWorkspacesInUseDef,
      PyHasUserRunCommandsDef,
      PyContainsPythonDistDef,
      PyGetIdleTimeDef,
      PyExtraHashValueDef,
      PySetMainUIInputDeviceDef,
      PyGetUIScaleDef,
      PySetUIScaleDef,
      PyGetThreadNameDef,
      PySetThreadNameDef,
      PyInLogicThreadDef,
      PyInMainMenuDef,
      PyRequestPermissionDef,
      PyCanRequestPermissionDef,
      PyHavePermissionDef,
      PyAddNetworkAvailabilityCallbackDef,
      PyUnlockAllInputDef,
      PyLockAllInputDef,
      PySetUpSigIntDef,
      PyGetSimpleSoundDef,
      PyApSimpleSoundGetDef,
      PyHasTouchScreenDef,
      PyHasGyroDef,
      PyNativeStackTraceDef,
      PySupportsOpenDirExternallyDef,
      PyOpenDirExternallyDef,
      PyFatalErrorDef,
      PyDevConsoleAddButtonDef,
      PyDevConsoleAddTextDef,
      PyDevConsoleAddPythonTerminalDef,
      PyDevConsoleTabWidthDef,
      PyDevConsoleTabHeightDef,
      PyDevConsoleBaseScaleDef,
      PyDevConsoleRequestRefreshDef,
      PyAssetLoadsAllowedDef,
      PyUsingGooglePlayGameServicesDef,
      PyUsingGameCenterDef,
      PyNativeReviewRequestSupportedDef,
      PyAdPrivacyOptionsRequiredDef,
      PyShowAdPrivacyOptionsDef,
      PyDeviceHapticsSupportedDef,
      PyNativeReviewRequestDef,
      PyTempTestingDef,
      PyOpenFileExternallyDef,
      PyGetInputIdleTimeDef,
      PyMenuPressDef,
      PyRequestMainUIDef,
      PyGetDrawVirtualSafeAreaBoundsDef,
      PySetDrawVirtualSafeAreaBoundsDef,
      PyGetDrawVirtualBoundsDef,
      PySetDrawVirtualBoundsDef,
      PyGetDebugBoundsDef,
      PySetDebugBoundsDef,
      PyGetDebugDrawDef,
      PySetDebugDrawDef,
      PyGetForceMaxVirtualBoundsMarginsDef,
      PySetForceMaxVirtualBoundsMarginsDef,
      PyVirtualBoundsProjectProbeDef,
      PyVirtualBoundsCalcProbeDef,
      PyVirtualBoundsMaxMarginsProbeDef,
      PyScreenInsetsBlendProbeDef,
      PyGetInitialAppConfigDef,
      PySetAppConfigDef,
      PyUpdateInternalLoggerLevelsDef,
      PySuppressConfigAndStateWritesDef,
      PyGetSuppressConfigAndStateWritesDef,
      PyReloadHooksDef,
      PyDebugSimulateSuspendDef,
      PySimpleDialogCreateDef,
      PySimpleDialogUpdateDef,
      PySimpleDialogDismissDef,
  };
}

#pragma clang diagnostic pop

}  // namespace ballistica::base
