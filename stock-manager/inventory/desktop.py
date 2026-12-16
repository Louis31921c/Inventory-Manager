"""The desktop app: a window of its own, the pages served from inside it.

Nothing listens outside this machine: the server binds to 127.0.0.1 on a free port and stops when
the window closes.
"""

import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

TITLE = "Stock Manager"
ICON = Path(__file__).resolve().parent / "web_ui" / "icon.png"


def dress(window):
    """The app's own logo on the window and in the task bar, a stock icon if it is missing."""
    try:
        window.set_icon_from_file(str(ICON))
    except Exception:
        window.set_icon_name("utilities-terminal")


APP_ID = "stock-manager"           # what the task bar matches to the launcher file below


def install_launcher():
    """Write the menu entry the task bar looks the window's icon up in.

    A window only gets its icon in the task bar of a modern desktop (KDE, GNOME, Wayland) through a
    .desktop file whose name matches the program's id. The window's own icon is not enough there.
    Rewritten each start so the paths stay right if the folder moves."""
    folder = Path.home() / ".local" / "share" / "applications"
    text = (f"[Desktop Entry]\nType=Application\nName={TITLE}\nIcon={ICON}\n"
            f"Exec={sys.executable} -m inventory.desktop\nPath={ICON.parents[2]}\n"
            f"Terminal=false\nCategories=Office;\nStartupWMClass={APP_ID}\n")
    target = folder / f"{APP_ID}.desktop"
    try:
        if not target.exists() or target.read_text() != text:
            folder.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    except OSError:
        pass                                           # a read-only home: the window icon still works


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_until_up(url, timeout=120):
    # Long enough for the first start, when a new database is filled before the server opens.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            time.sleep(0.15)
    return False


def start_server(port):
    from . import server

    thread = threading.Thread(target=server.serve, kwargs={"port": port}, daemon=True)
    thread.start()
    return thread


def downloads_dir():
    folder = os.environ.get("XDG_DOWNLOAD_DIR") or Path.home() / "Downloads"
    folder = Path(folder).expanduser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = Path.home()
    return folder


def free_name(folder, suggested):
    name = Path(suggested or "download").name or "download"
    target = folder / name
    stem, dot, suffix = name.partition(".")
    count = 2
    while target.exists():
        target = folder / f"{stem}-{count}{dot}{suffix}"
        count += 1
    return target


def wire_downloads(context, tell):
    """WebKit drops a download on the floor unless somebody says where it goes."""
    def decide(download, suggested):
        target = free_name(downloads_dir(), suggested)
        download.set_destination(target.as_uri())
        return True

    def finished(download):
        path = download.get_destination() or ""
        tell(f"Saved to {path.removeprefix('file://')}")

    def failed(download, error):
        tell(f"The download failed: {error}")

    def started(_context, download):
        download.connect("decide-destination", decide)
        download.connect("finished", finished)
        download.connect("failed", failed)

    context.connect("download-started", started)


def _name_of(action):
    try:
        path = action.get_request().get_uri().rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        path = ""
    return path or "window"


def open_window(url, stop):
    """A GTK WebKit window. Returns False when the toolkit is not installed."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        try:
            gi.require_version("WebKit2", "4.1")
        except ValueError:
            gi.require_version("WebKit2", "4.0")
        from gi.repository import Gdk, Gtk, WebKit2
    except (ImportError, ValueError):
        return False
    # GTK can be installed and still have no screen to draw on (a remote shell, a bare
    # session). Making a window would then crash, so the browser is used instead.
    if not Gtk.init_check()[0]:
        return False

    from gi.repository import GLib

    GLib.set_prgname(APP_ID)
    GLib.set_application_name(TITLE)
    install_launcher()
    try:
        Gtk.Window.set_default_icon_from_file(str(ICON))     # every window of the app, the extra ones too
    except Exception:
        pass
    window = Gtk.Window(title=TITLE)
    window.set_default_size(1180, 820)
    dress(window)

    view = WebKit2.WebView()
    view.load_uri(url)
    settings = view.get_settings()
    settings.set_property("enable-developer-extras", True)
    window.add(view)

    def shut(*_):
        stop()
        Gtk.main_quit()

    window.connect("destroy", shut)

    def window_keys(which, web):
        """F11 fills the screen; ctrl-R reads the page again, ctrl-shift-R the whole lot."""
        def on_key(_widget, event):
            held = event.state & Gdk.ModifierType.CONTROL_MASK
            if event.keyval == Gdk.KEY_F11:
                if which.get_window().get_state() & Gdk.WindowState.FULLSCREEN:
                    which.unfullscreen()
                else:
                    which.fullscreen()
                return True
            if held and event.keyval in (Gdk.KEY_r, Gdk.KEY_R):
                if event.state & Gdk.ModifierType.SHIFT_MASK:
                    web.reload_bypass_cache()
                else:
                    web.reload()
                return True
            return False
        return on_key

    def second_window(source, action):
        """window.open() from the page: its own window, not a tab and not a browser."""
        child = WebKit2.WebView.new_with_related_view(source)
        extra = Gtk.Window(title=f"{TITLE} - {_name_of(action)}")
        extra.set_default_size(1180, 900)
        dress(extra)
        extra.add(child)
        extra.connect("key-press-event", window_keys(extra, child))
        child.connect("create", second_window)
        child.connect("notify::title",
                      lambda view, _spec: extra.set_title(f"{TITLE} - {view.get_title()}"))
        child.connect("ready-to-show", lambda *_: extra.show_all())
        child.connect("close", lambda *_: extra.destroy())
        return child

    def tell(message):
        print(message, flush=True)
        bar = Gtk.MessageDialog(transient_for=window, modal=False,
                                message_type=Gtk.MessageType.INFO,
                                buttons=Gtk.ButtonsType.OK, text=message)
        bar.connect("response", lambda dialog, _response: dialog.destroy())
        bar.show()

    def open_door(manager, result):
        """A shortcut asked for by name, opened from this window.

        The desktop only raises what a window that has the focus asks it to open: a
        process started behind the server's back is let run, and its page stays hidden
        behind this one. Asking through the window is what brings it to the front.
        """
        try:
            value = result.get_js_value().to_string()
        except AttributeError:
            value = result.get_value().to_string()
        try:
            from . import audit, server, shortcuts

            name, uri, ready = shortcuts.door_uri(value, server.config.data_dir)
            if not ready:
                return tell(f"{name} is not there: {uri}")
            audit.record(server.config.db_path, server.config.user, "shortcut.open", name)

            def open_new():
                try:
                    Gtk.show_uri_on_window(window, uri, Gdk.CURRENT_TIME)
                except Exception as e:
                    tell(f"The shortcut did not open: {e}")

            # Already open in a browser: go back to that window rather than make a tab.
            title = shortcuts.WINDOW_TITLES.get(value)
            if title:
                from . import windows

                windows.raise_existing(title, lambda found: found or open_new())
            else:
                open_new()
        except Exception as e:
            tell(f"The shortcut did not open: {e}")

    manager = view.get_user_content_manager()
    manager.register_script_message_handler("door")
    manager.connect("script-message-received::door", open_door)

    wire_downloads(view.get_context(), tell)
    view.connect("create", second_window)
    window.connect("key-press-event", window_keys(window, view))
    window.show_all()
    Gtk.main()
    return True


def open_browser(url):
    import webbrowser

    webbrowser.open(url)
    print(f"{TITLE} is at {url}", flush=True)
    print("press Ctrl+C here to stop it", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def main(argv=None):
    port = free_port()
    url = f"http://127.0.0.1:{port}/"
    start_server(port)
    if not wait_until_up(url):
        print("the program did not start", file=sys.stderr)
        return 1

    stopped = threading.Event()

    def stop():
        if stopped.is_set():
            return
        stopped.set()
        try:
            request = urllib.request.Request(url + "exit", method="POST")
            urllib.request.urlopen(request, timeout=2).read()
        except Exception:
            pass

    if not open_window(url, stop):
        open_browser(url)
    stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
