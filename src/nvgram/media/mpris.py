"""Linux MPRIS2 D-Bus media session integration (org.mpris.MediaPlayer2.nvgram)."""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

MPRIS_BUS_NAME = "org.mpris.MediaPlayer2.nvgram"
MPRIS_OBJECT_PATH = "/org/mpris/MediaPlayer2"
MPRIS_ROOT_IFACE = "org.mpris.MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"

_MPRIS_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek">
      <arg direction="in" name="Offset" type="x"/>
    </method>
    <method name="SetPosition">
      <arg direction="in" name="TrackId" type="o"/>
      <arg direction="in" name="Position" type="x"/>
    </method>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="Rate" type="d" access="readwrite"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""


class MPRISService:
    """Publishes playback state/metadata to the OS via MPRIS2 and handles hardware media keys."""

    def __init__(
        self,
        *,
        on_play: Callable[[], None],
        on_pause: Callable[[], None],
        on_play_pause: Callable[[], None],
        on_stop: Callable[[], None],
        on_next: Callable[[], None],
        on_previous: Callable[[], None],
        on_seek_relative: Callable[[float], None],
        on_set_position: Callable[[float], None],
        on_set_volume: Callable[[float], None],
        on_set_rate: Callable[[float], None],
        on_raise: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        get_state: Callable[[], dict[str, Any]],
    ) -> None:
        self._on_play = on_play
        self._on_pause = on_pause
        self._on_play_pause = on_play_pause
        self._on_stop = on_stop
        self._on_next = on_next
        self._on_previous = on_previous
        self._on_seek_relative = on_seek_relative
        self._on_set_position = on_set_position
        self._on_set_volume = on_set_volume
        self._on_set_rate = on_set_rate
        self._on_raise = on_raise
        self._on_quit = on_quit
        self._get_state = get_state

        self._backend: Any = None
        if sys.platform.startswith("linux"):
            self._start_linux()

    def _start_linux(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib  # type: ignore

            self._backend = _GiMprisBackend(self, Gio, GLib)
            self._backend.start()
            return
        except Exception:
            pass

        try:
            self._backend = _CtypesGioMprisBackend(self)
            self._backend.start()
        except Exception as err:
            logger.debug("MPRIS2 D-Bus registration unavailable: %s", err)
            self._backend = None

    def notify_changed(self, *, include_metadata: bool = False) -> None:
        if self._backend is not None:
            try:
                self._backend.notify_changed(include_metadata=include_metadata)
            except Exception:
                pass

    def close(self) -> None:
        if self._backend is not None:
            try:
                self._backend.close()
            except Exception:
                pass
            self._backend = None

    def _handle_method(self, iface: str, method: str, args: tuple[Any, ...]) -> None:
        if iface == MPRIS_ROOT_IFACE:
            if method == "Raise" and self._on_raise:
                self._on_raise()
            elif method == "Quit" and self._on_quit:
                self._on_quit()
            return

        if iface == MPRIS_PLAYER_IFACE:
            if method == "Play":
                self._on_play()
            elif method == "Pause":
                self._on_pause()
            elif method == "PlayPause":
                self._on_play_pause()
            elif method == "Stop":
                self._on_stop()
            elif method == "Next":
                self._on_next()
            elif method == "Previous":
                self._on_previous()
            elif method == "Seek" and args:
                self._on_seek_relative(float(args[0]) / 1_000_000.0)
            elif method == "SetPosition" and len(args) >= 2:
                self._on_set_position(max(0.0, float(args[1]) / 1_000_000.0))


class _GiMprisBackend:
    """MPRIS2 backend using PyGObject Gio (used in Flatpak and GNOME desktops)."""

    def __init__(self, owner: MPRISService, gio: Any, glib: Any) -> None:
        self._owner = owner
        self._gio = gio
        self._glib = glib
        self._owner_id = 0
        self._reg_ids: list[int] = []
        self._conn: Any = None
        self._node = gio.DBusNodeInfo.new_for_xml(_MPRIS_XML)

    def start(self) -> None:
        self._owner_id = self._gio.bus_own_name(
            self._gio.BusType.SESSION,
            MPRIS_BUS_NAME,
            self._gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            None,
            None,
        )

    def _on_bus_acquired(self, conn: Any, _name: str) -> None:
        self._conn = conn
        for iface_info in self._node.interfaces:
            reg_id = conn.register_object(
                MPRIS_OBJECT_PATH,
                iface_info,
                self._on_method_call,
                self._on_get_property,
                self._on_set_property,
            )
            if reg_id:
                self._reg_ids.append(reg_id)

    def _on_method_call(
        self,
        _conn: Any,
        _sender: str,
        _path: str,
        iface: str,
        method: str,
        params: Any,
        invocation: Any,
    ) -> None:
        args = params.unpack() if params is not None else ()
        try:
            self._owner._handle_method(iface, method, args)
        finally:
            invocation.return_value(None)

    def _metadata_variant(self, st: dict[str, Any]) -> Any:
        GLib = self._glib
        mid = int(st.get("message_id") or 0)
        track_path = f"/in/ashuchoudhury/nvgram/track/{max(0, mid)}"
        meta: dict[str, Any] = {
            "mpris:trackid": GLib.Variant("o", track_path),
            "xesam:title": GLib.Variant("s", str(st.get("title") or "NVGram Audio")),
        }
        artist = str(st.get("artist") or "")
        if artist:
            meta["xesam:artist"] = GLib.Variant("as", [artist])
        dur_us = int(max(0.0, float(st.get("duration") or 0.0)) * 1_000_000)
        if dur_us > 0:
            meta["mpris:length"] = GLib.Variant("x", dur_us)
        return GLib.Variant("a{sv}", meta)

    def _on_get_property(
        self, _conn: Any, _sender: str, _path: str, iface: str, prop: str
    ) -> Any:
        GLib = self._glib
        if iface == MPRIS_ROOT_IFACE:
            mapping = {
                "CanQuit": GLib.Variant("b", True),
                "CanRaise": GLib.Variant("b", True),
                "HasTrackList": GLib.Variant("b", False),
                "Identity": GLib.Variant("s", "NVGram"),
                "DesktopEntry": GLib.Variant("s", "in.ashuchoudhury.nvgram"),
                "SupportedUriSchemes": GLib.Variant("as", ["file"]),
                "SupportedMimeTypes": GLib.Variant(
                    "as", ["audio/ogg", "audio/mpeg", "audio/mp4", "audio/flac", "audio/wav"]
                ),
            }
            return mapping.get(prop)

        st = self._owner._get_state()
        if prop == "PlaybackStatus":
            return GLib.Variant("s", st.get("status", "Stopped"))
        if prop == "Rate":
            return GLib.Variant("d", float(st.get("speed", 1.0)))
        if prop == "MinimumRate":
            return GLib.Variant("d", 0.5)
        if prop == "MaximumRate":
            return GLib.Variant("d", 2.0)
        if prop == "Volume":
            return GLib.Variant("d", float(st.get("volume", 1.0)))
        if prop == "Position":
            return GLib.Variant("x", int(max(0.0, float(st.get("position", 0.0))) * 1_000_000))
        if prop == "Metadata":
            return self._metadata_variant(st)
        if prop in ("CanGoNext", "CanGoPrevious", "CanPlay", "CanPause", "CanSeek", "CanControl"):
            return GLib.Variant("b", True)
        return None

    def _on_set_property(
        self, _conn: Any, _sender: str, _path: str, iface: str, prop: str, value: Any
    ) -> bool:
        if iface != MPRIS_PLAYER_IFACE:
            return False
        if prop == "Volume":
            self._owner._on_set_volume(float(value.unpack()))
            return True
        if prop == "Rate":
            self._owner._on_set_rate(float(value.unpack()))
            return True
        return False

    def notify_changed(self, *, include_metadata: bool = False) -> None:
        if self._conn is None:
            return
        GLib = self._glib
        st = self._owner._get_state()
        changed: dict[str, Any] = {
            "PlaybackStatus": GLib.Variant("s", st.get("status", "Stopped")),
            "Volume": GLib.Variant("d", float(st.get("volume", 1.0))),
            "Rate": GLib.Variant("d", float(st.get("speed", 1.0))),
        }
        if include_metadata:
            changed["Metadata"] = self._metadata_variant(st)
        self._conn.emit_signal(
            None,
            MPRIS_OBJECT_PATH,
            "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (MPRIS_PLAYER_IFACE, changed, [])),
        )

    def close(self) -> None:
        if self._conn is not None:
            for reg_id in self._reg_ids:
                self._conn.unregister_object(reg_id)
            self._reg_ids.clear()
        if self._owner_id:
            self._gio.bus_unown_name(self._owner_id)
            self._owner_id = 0


class _CtypesGioMprisBackend:
    """Fallback MPRIS2 backend using libgio-2.0.so.0 via ctypes (no PyGObject required)."""

    def __init__(self, owner: MPRISService) -> None:
        self._owner = owner
        self._gio = ctypes.CDLL("libgio-2.0.so.0")
        self._glib = ctypes.CDLL("libglib-2.0.so.0")
        self._owner_id = 0
        self._conn: int = 0
        self._reg_ids: list[int] = []
        self._refs: list[Any] = []
        self._setup_ctypes()

    def _setup_ctypes(self) -> None:
        gio, glib = self._gio, self._glib
        gio.g_bus_own_name.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        gio.g_bus_own_name.restype = ctypes.c_uint
        gio.g_bus_unown_name.argtypes = [ctypes.c_uint]
        gio.g_bus_unown_name.restype = None
        gio.g_dbus_node_info_new_for_xml.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        gio.g_dbus_node_info_new_for_xml.restype = ctypes.c_void_p
        gio.g_dbus_node_info_lookup_interface.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        gio.g_dbus_node_info_lookup_interface.restype = ctypes.c_void_p
        gio.g_dbus_connection_register_object.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        gio.g_dbus_connection_register_object.restype = ctypes.c_uint
        gio.g_dbus_connection_unregister_object.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        gio.g_dbus_connection_unregister_object.restype = ctypes.c_int
        gio.g_dbus_method_invocation_return_value.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gio.g_dbus_method_invocation_return_value.restype = None
        gio.g_dbus_connection_emit_signal.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        gio.g_dbus_connection_emit_signal.restype = ctypes.c_int

        glib.g_variant_new_string.argtypes = [ctypes.c_char_p]
        glib.g_variant_new_string.restype = ctypes.c_void_p
        glib.g_variant_new_object_path.argtypes = [ctypes.c_char_p]
        glib.g_variant_new_object_path.restype = ctypes.c_void_p
        glib.g_variant_new_boolean.argtypes = [ctypes.c_int]
        glib.g_variant_new_boolean.restype = ctypes.c_void_p
        glib.g_variant_new_double.argtypes = [ctypes.c_double]
        glib.g_variant_new_double.restype = ctypes.c_void_p
        glib.g_variant_new_int64.argtypes = [ctypes.c_int64]
        glib.g_variant_new_int64.restype = ctypes.c_void_p
        glib.g_variant_get_double.argtypes = [ctypes.c_void_p]
        glib.g_variant_get_double.restype = ctypes.c_double
        glib.g_variant_get_child_value.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        glib.g_variant_get_child_value.restype = ctypes.c_void_p
        glib.g_variant_get_int64.argtypes = [ctypes.c_void_p]
        glib.g_variant_get_int64.restype = ctypes.c_int64
        glib.g_variant_unref.argtypes = [ctypes.c_void_p]
        glib.g_variant_unref.restype = None
        glib.g_variant_builder_new.argtypes = [ctypes.c_void_p]
        glib.g_variant_builder_new.restype = ctypes.c_void_p
        glib.g_variant_builder_add_value.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        glib.g_variant_builder_add_value.restype = None
        glib.g_variant_builder_end.argtypes = [ctypes.c_void_p]
        glib.g_variant_builder_end.restype = ctypes.c_void_p
        glib.g_variant_builder_unref.argtypes = [ctypes.c_void_p]
        glib.g_variant_builder_unref.restype = None
        glib.g_variant_new_dict_entry.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        glib.g_variant_new_dict_entry.restype = ctypes.c_void_p
        glib.g_variant_new_variant.argtypes = [ctypes.c_void_p]
        glib.g_variant_new_variant.restype = ctypes.c_void_p
        glib.g_variant_new_strv.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_ssize_t]
        glib.g_variant_new_strv.restype = ctypes.c_void_p
        glib.g_variant_type_new.argtypes = [ctypes.c_char_p]
        glib.g_variant_type_new.restype = ctypes.c_void_p
        glib.g_variant_type_free.argtypes = [ctypes.c_void_p]
        glib.g_variant_type_free.restype = None
        glib.g_variant_new_tuple.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t]
        glib.g_variant_new_tuple.restype = ctypes.c_void_p

    def _build_dict(self, items: list[tuple[str, int]]) -> int:
        glib = self._glib
        vt = glib.g_variant_type_new(b"a{sv}")
        builder = glib.g_variant_builder_new(ctypes.c_void_p(vt))
        for key, val_ptr in items:
            k_var = glib.g_variant_new_string(key.encode("utf-8"))
            v_var = glib.g_variant_new_variant(ctypes.c_void_p(val_ptr))
            entry = glib.g_variant_new_dict_entry(ctypes.c_void_p(k_var), ctypes.c_void_p(v_var))
            glib.g_variant_builder_add_value(ctypes.c_void_p(builder), ctypes.c_void_p(entry))
        res = glib.g_variant_builder_end(ctypes.c_void_p(builder))
        glib.g_variant_builder_unref(ctypes.c_void_p(builder))
        glib.g_variant_type_free(ctypes.c_void_p(vt))
        return int(res)

    def _strv(self, values: list[str]) -> int:
        arr = (ctypes.c_char_p * len(values))(*[v.encode("utf-8") for v in values])
        return int(self._glib.g_variant_new_strv(arr, len(values)))

    def _metadata_dict(self, st: dict[str, Any]) -> int:
        glib = self._glib
        mid = int(st.get("message_id") or 0)
        track_path = f"/in/ashuchoudhury/nvgram/track/{max(0, mid)}".encode("utf-8")
        items: list[tuple[str, int]] = [
            ("mpris:trackid", int(glib.g_variant_new_object_path(track_path))),
            ("xesam:title", int(glib.g_variant_new_string(str(st.get("title") or "NVGram Audio").encode("utf-8")))),
        ]
        artist = str(st.get("artist") or "")
        if artist:
            items.append(("xesam:artist", self._strv([artist])))
        dur_us = int(max(0.0, float(st.get("duration") or 0.0)) * 1_000_000)
        if dur_us > 0:
            items.append(("mpris:length", int(glib.g_variant_new_int64(dur_us))))
        return self._build_dict(items)

    def start(self) -> None:
        node = self._gio.g_dbus_node_info_new_for_xml(_MPRIS_XML.encode("utf-8"), None)
        if not node:
            raise RuntimeError("Failed to parse MPRIS XML")

        method_cb_type = ctypes.CFUNCTYPE(
            None,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        get_cb_type = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        set_cb_type = ctypes.CFUNCTYPE(
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        bus_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p)

        class _VTable(ctypes.Structure):
            _fields_ = [
                ("method_call", method_cb_type),
                ("get_property", get_cb_type),
                ("set_property", set_cb_type),
                ("padding", ctypes.c_void_p * 8),
            ]

        def _on_method(_conn, _sender, _path, iface_b, method_b, params, invocation, _ud):
            iface = iface_b.decode("utf-8")
            method = method_b.decode("utf-8")
            args: tuple[Any, ...] = ()
            if method == "Seek" and params:
                c0 = self._glib.g_variant_get_child_value(ctypes.c_void_p(params), 0)
                args = (self._glib.g_variant_get_int64(ctypes.c_void_p(c0)),)
                self._glib.g_variant_unref(ctypes.c_void_p(c0))
            elif method == "SetPosition" and params:
                c1 = self._glib.g_variant_get_child_value(ctypes.c_void_p(params), 1)
                args = (None, self._glib.g_variant_get_int64(ctypes.c_void_p(c1)))
                self._glib.g_variant_unref(ctypes.c_void_p(c1))
            try:
                self._owner._handle_method(iface, method, args)
            finally:
                self._gio.g_dbus_method_invocation_return_value(ctypes.c_void_p(invocation), None)

        def _on_get(_conn, _sender, _path, iface_b, prop_b, _err, _ud):
            iface = iface_b.decode("utf-8")
            prop = prop_b.decode("utf-8")
            glib = self._glib
            if iface == MPRIS_ROOT_IFACE:
                if prop in ("CanQuit", "CanRaise"):
                    return glib.g_variant_new_boolean(1)
                if prop == "HasTrackList":
                    return glib.g_variant_new_boolean(0)
                if prop == "Identity":
                    return glib.g_variant_new_string(b"NVGram")
                if prop == "DesktopEntry":
                    return glib.g_variant_new_string(b"in.ashuchoudhury.nvgram")
                if prop == "SupportedUriSchemes":
                    return self._strv(["file"])
                if prop == "SupportedMimeTypes":
                    return self._strv(["audio/ogg", "audio/mpeg", "audio/mp4", "audio/flac", "audio/wav"])
                return None

            st = self._owner._get_state()
            if prop == "PlaybackStatus":
                return glib.g_variant_new_string(str(st.get("status", "Stopped")).encode("utf-8"))
            if prop == "Rate":
                return glib.g_variant_new_double(float(st.get("speed", 1.0)))
            if prop == "MinimumRate":
                return glib.g_variant_new_double(0.5)
            if prop == "MaximumRate":
                return glib.g_variant_new_double(2.0)
            if prop == "Volume":
                return glib.g_variant_new_double(float(st.get("volume", 1.0)))
            if prop == "Position":
                return glib.g_variant_new_int64(int(max(0.0, float(st.get("position", 0.0))) * 1_000_000))
            if prop == "Metadata":
                return self._metadata_dict(st)
            if prop in ("CanGoNext", "CanGoPrevious", "CanPlay", "CanPause", "CanSeek", "CanControl"):
                return glib.g_variant_new_boolean(1)
            return None

        def _on_set(_conn, _sender, _path, iface_b, prop_b, value, _err, _ud):
            if iface_b.decode("utf-8") != MPRIS_PLAYER_IFACE:
                return 0
            prop = prop_b.decode("utf-8")
            val = float(self._glib.g_variant_get_double(ctypes.c_void_p(value)))
            if prop == "Volume":
                self._owner._on_set_volume(val)
                return 1
            if prop == "Rate":
                self._owner._on_set_rate(val)
                return 1
            return 0

        vtable = _VTable(
            method_cb_type(_on_method),
            get_cb_type(_on_get),
            set_cb_type(_on_set),
        )

        def _on_bus(conn, _name, _ud):
            self._conn = int(conn)
            for iface_name in (MPRIS_ROOT_IFACE.encode(), MPRIS_PLAYER_IFACE.encode()):
                info = self._gio.g_dbus_node_info_lookup_interface(ctypes.c_void_p(node), iface_name)
                if info:
                    reg_id = self._gio.g_dbus_connection_register_object(
                        ctypes.c_void_p(conn),
                        MPRIS_OBJECT_PATH.encode("utf-8"),
                        ctypes.c_void_p(info),
                        ctypes.byref(vtable),
                        None,
                        None,
                        None,
                    )
                    if reg_id:
                        self._reg_ids.append(int(reg_id))

        bus_cb = bus_cb_type(_on_bus)
        self._refs.extend([vtable, bus_cb])
        self._owner_id = int(
            self._gio.g_bus_own_name(
                2,  # G_BUS_TYPE_SESSION
                MPRIS_BUS_NAME.encode("utf-8"),
                0,
                bus_cb,
                None,
                None,
                None,
                None,
            )
        )

    def notify_changed(self, *, include_metadata: bool = False) -> None:
        if not self._conn:
            return
        glib = self._glib
        st = self._owner._get_state()
        items: list[tuple[str, int]] = [
            ("PlaybackStatus", int(glib.g_variant_new_string(str(st.get("status", "Stopped")).encode("utf-8")))),
            ("Volume", int(glib.g_variant_new_double(float(st.get("volume", 1.0))))),
            ("Rate", int(glib.g_variant_new_double(float(st.get("speed", 1.0))))),
        ]
        if include_metadata:
            items.append(("Metadata", self._metadata_dict(st)))
        changed_dict = self._build_dict(items)
        empty_as = self._strv([])
        iface_str = int(glib.g_variant_new_string(MPRIS_PLAYER_IFACE.encode("utf-8")))
        children = (ctypes.c_void_p * 3)(
            ctypes.c_void_p(iface_str),
            ctypes.c_void_p(changed_dict),
            ctypes.c_void_p(empty_as),
        )
        tup = glib.g_variant_new_tuple(children, 3)
        self._gio.g_dbus_connection_emit_signal(
            ctypes.c_void_p(self._conn),
            None,
            MPRIS_OBJECT_PATH.encode("utf-8"),
            b"org.freedesktop.DBus.Properties",
            b"PropertiesChanged",
            ctypes.c_void_p(tup),
            None,
        )

    def close(self) -> None:
        if self._conn and self._reg_ids:
            for reg_id in self._reg_ids:
                self._gio.g_dbus_connection_unregister_object(ctypes.c_void_p(self._conn), reg_id)
            self._reg_ids.clear()
        if self._owner_id:
            self._gio.g_bus_unown_name(self._owner_id)
            self._owner_id = 0
