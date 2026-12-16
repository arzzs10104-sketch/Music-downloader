"""
Audio Downloader (Android + Desktop) - dibuat dengan Kivy

* Tempel link langsung ke file audio (mp3, wav, flac, ogg, m4a, ...) lalu unduh.
* Cari musik legal (domain publik / Creative Commons) di Internet Archive.
* Di Android: pakai DownloadManager bawaan sistem -> file masuk ke folder
  Music/AudioDownloader, ada notifikasi, tidak butuh izin penyimpanan.
* Di PC: file masuk ke ~/Music/AudioDownloader (untuk uji coba: python main.py).

Hanya untuk konten yang boleh kamu unduh (karya sendiri, domain publik, lisensi bebas).
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import requests
from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.progressbar import ProgressBar
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.togglebutton import ToggleButton
from kivy.utils import escape_markup, platform

HEADERS = {"User-Agent": "Mozilla/5.0 (AudioDownloader)"}
AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus", ".aac", ".wma"}
PRIORITY_HIGH = [".flac", ".wav", ".mp3", ".m4a", ".ogg", ".opus", ".aac", ".wma"]
PRIORITY_SMALL = [".mp3", ".m4a", ".ogg", ".opus", ".aac", ".flac", ".wav", ".wma"]
SUBFOLDER = "AudioDownloader"


def sanitize(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "audio"


def filename_from_url(url: str) -> str:
    return sanitize(Path(unquote(urlparse(url).path)).name or "audio_download")


def unique_path(p: Path) -> Path:
    i = 1
    cand = p
    while cand.exists():
        cand = p.with_name(f"{p.stem} ({i}){p.suffix}")
        i += 1
    return cand


# ------------------------------------------------------------ Android bridge
if platform == "android":
    from jnius import autoclass, cast

    _Context = autoclass("android.content.Context")
    _Activity = autoclass("org.kivy.android.PythonActivity")
    _DM = autoclass("android.app.DownloadManager")
    _Request = autoclass("android.app.DownloadManager$Request")
    _Query = autoclass("android.app.DownloadManager$Query")
    _Env = autoclass("android.os.Environment")
    _Uri = autoclass("android.net.Uri")

    def _dm():
        act = _Activity.mActivity
        return cast("android.app.DownloadManager", act.getSystemService(_Context.DOWNLOAD_SERVICE))

    def android_enqueue(url: str, name: str) -> int:
        req = _Request(_Uri.parse(url))
        req.setTitle(name)
        req.setNotificationVisibility(_Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
        req.setDestinationInExternalPublicDir(_Env.DIRECTORY_MUSIC, f"{SUBFOLDER}/{name}")
        return _dm().enqueue(req)

    def android_status(download_id: int):
        """Return (status, bytes_done, bytes_total)."""
        cur = _dm().query(_Query().setFilterById(download_id))
        try:
            if not cur.moveToFirst():
                return None, 0, 0
            status = cur.getInt(cur.getColumnIndex(_DM.COLUMN_STATUS))
            done = cur.getLong(cur.getColumnIndex(_DM.COLUMN_BYTES_DOWNLOADED_SO_FAR))
            total = cur.getLong(cur.getColumnIndex(_DM.COLUMN_TOTAL_SIZE_BYTES))
            return status, done, total
        finally:
            cur.close()

    def android_cancel(download_id: int):
        _dm().remove(download_id)

    STATUS_OK = _DM.STATUS_SUCCESSFUL
    STATUS_FAIL = _DM.STATUS_FAILED


class Item:
    def __init__(self, url, name=None):
        self.url = url
        self.name = sanitize(name) if name else filename_from_url(url)
        self.state = "Menunggu"
        self.pct = 0
        self.dl_id = None
        self.cancel = False
        self.bar = None
        self.lbl = None

    @property
    def active(self):
        return self.state in ("Mengunduh", "Antre")


class AudioApp(App):
    title = "Audio Downloader"

    # ---------------------------------------------------------------- UI
    def build(self):
        Window.softinput_mode = "below_target"
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.items: list[Item] = []
        self.android_active: list[Item] = []
        self._poller = None

        root = BoxLayout(orientation="vertical", padding=dp(8), spacing=dp(6))
        root.add_widget(Label(text="[b]Audio Downloader[/b]", markup=True, font_size=dp(20),
                              size_hint_y=None, height=dp(36)))

        self.urls = TextInput(hint_text="Tempel link langsung ke file audio (satu per baris)",
                              size_hint_y=None, height=dp(88))
        root.add_widget(self.urls)

        row = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6))
        row.add_widget(Button(text="Tambah link", on_release=lambda *_: self.add_from_text()))
        row.add_widget(Button(text="Mulai semua", on_release=lambda *_: self.start_all()))
        row.add_widget(Button(text="Batalkan", on_release=lambda *_: self.cancel_all()))
        root.add_widget(row)

        srow = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6))
        self.query = TextInput(hint_text="Cari musik legal (Internet Archive)", multiline=False,
                               on_text_validate=lambda *_: self.search())
        srow.add_widget(self.query)
        srow.add_widget(Button(text="Cari", size_hint_x=None, width=dp(80),
                               on_release=lambda *_: self.search()))
        root.add_widget(srow)

        self.quality = ToggleButton(text="Sumber: kualitas tertinggi (FLAC/WAV)",
                                    size_hint_y=None, height=dp(36))
        self.quality.bind(state=self._quality_changed)
        root.add_widget(self.quality)

        self.results = self._scroll_grid(root, height=dp(150))
        root.add_widget(Label(text="Antrean unduhan", size_hint_y=None, height=dp(26)))
        self.queue_grid = self._scroll_grid(root, height=None)

        self.status = Label(text="Siap.", size_hint_y=None, height=dp(26), font_size=dp(12))
        root.add_widget(self.status)
        self._request_notification_permission()
        return root

    def _scroll_grid(self, parent, height):
        sv = ScrollView(size_hint_y=None if height else 1)
        if height:
            sv.height = height
        grid = GridLayout(cols=1, size_hint_y=None, spacing=dp(4))
        grid.bind(minimum_height=grid.setter("height"))
        sv.add_widget(grid)
        parent.add_widget(sv)
        return grid

    def _quality_changed(self, _w, state):
        self.quality.text = ("Sumber: hemat ruang (MP3)" if state == "down"
                             else "Sumber: kualitas tertinggi (FLAC/WAV)")

    def _request_notification_permission(self):
        if platform != "android":
            return
        try:
            from android.permissions import request_permissions
            request_permissions(["android.permission.POST_NOTIFICATIONS"])
        except Exception:  # noqa: BLE001
            pass

    def say(self, text):
        Clock.schedule_once(lambda _dt: setattr(self.status, "text", text))

    # ----------------------------------------------------------- antrean
    def add_from_text(self):
        lines = [l.strip() for l in self.urls.text.splitlines()]
        urls = [l for l in lines if l.lower().startswith(("http://", "https://"))]
        if not urls:
            self.say("Belum ada link valid (harus diawali http:// atau https://).")
            return
        n = self.add_items([(u, None) for u in urls])
        self.urls.text = ""
        self.say(f"{n} file ditambahkan.")

    def add_items(self, pairs):
        known = {i.url for i in self.items}
        added = 0
        for url, name in pairs:
            if url in known:
                continue
            it = Item(url, name)
            self.items.append(it)
            self.queue_grid.add_widget(self._make_row(it))
            known.add(url)
            added += 1
        return added

    def _make_row(self, it: Item):
        row = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(64))
        name = Label(text=it.name, halign="left", valign="middle", shorten=True,
                     shorten_from="right", size_hint_y=None, height=dp(24))
        name.bind(size=lambda w, _s: setattr(w, "text_size", w.size))
        it.bar = ProgressBar(max=100, value=0, size_hint_y=None, height=dp(12))
        it.lbl = Label(text=it.state, halign="left", valign="middle", font_size=dp(12),
                       size_hint_y=None, height=dp(22))
        it.lbl.bind(size=lambda w, _s: setattr(w, "text_size", w.size))
        for w in (name, it.bar, it.lbl):
            row.add_widget(w)
        return row

    def refresh(self, it: Item):
        def _do(_dt):
            if it.bar:
                it.bar.value = it.pct
                it.lbl.text = f"{it.state}  {it.pct}%" if it.state == "Mengunduh" else it.state
        Clock.schedule_once(_do)

    # ------------------------------------------------------------ unduh
    def start_all(self):
        todo = [i for i in self.items if i.state in ("Menunggu", "Dibatalkan") or i.state.startswith("Gagal")]
        if not todo:
            self.say("Tidak ada file yang menunggu.")
            return
        for it in todo:
            self.start(it)
        self.say(f"Memulai {len(todo)} unduhan...")

    def start(self, it: Item):
        it.cancel = False
        it.pct = 0
        it.state = "Mengunduh"
        self.refresh(it)
        if platform == "android":
            try:
                it.dl_id = android_enqueue(it.url, it.name)
            except Exception as e:  # noqa: BLE001
                it.state = f"Gagal: {str(e)[:60]}"
                self.refresh(it)
                return
            self.android_active.append(it)
            if self._poller is None:
                self._poller = Clock.schedule_interval(self._poll_android, 1.0)
        else:
            it.state = "Antre"
            self.refresh(it)
            self.pool.submit(self._desktop_download, it)

    def cancel_all(self):
        for it in self.items:
            if it.active:
                it.cancel = True
                if platform == "android" and it.dl_id is not None:
                    try:
                        android_cancel(it.dl_id)
                    except Exception:  # noqa: BLE001
                        pass
                    it.state = "Dibatalkan"
                    self.refresh(it)
        self.say("Membatalkan unduhan...")

    def _poll_android(self, _dt):
        for it in list(self.android_active):
            if it.cancel:
                self.android_active.remove(it)
                continue
            try:
                status, done, total = android_status(it.dl_id)
            except Exception:  # noqa: BLE001
                continue
            if status is None:
                it.state = "Dibatalkan"
                self.android_active.remove(it)
            elif status == STATUS_OK:
                it.pct, it.state = 100, "Selesai (Music/AudioDownloader)"
                self.android_active.remove(it)
            elif status == STATUS_FAIL:
                it.state = "Gagal: server menolak / koneksi putus"
                self.android_active.remove(it)
            elif total > 0:
                it.pct = int(done * 100 / total)
            self.refresh(it)
        if not self.android_active and self._poller is not None:
            self._poller.cancel()
            self._poller = None
            self.say("Semua unduhan selesai diproses.")

    def _desktop_download(self, it: Item):
        out = Path.home() / "Music" / SUBFOLDER
        part = None
        try:
            out.mkdir(parents=True, exist_ok=True)
            dest = unique_path(out / it.name)
            part = dest.with_name(dest.name + ".part")
            it.state = "Mengunduh"
            with requests.get(it.url, stream=True, timeout=30, headers=HEADERS) as r:
                r.raise_for_status()
                ctype = r.headers.get("Content-Type", "").lower()
                if (Path(it.name).suffix.lower() not in AUDIO_EXT
                        and "audio" not in ctype and "octet-stream" not in ctype):
                    raise ValueError("Link bukan file audio langsung")
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                with open(part, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if it.cancel:
                            raise InterruptedError()
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = done * 100 // total
                            if pct != it.pct:
                                it.pct = pct
                                self.refresh(it)
            part.replace(dest)
            it.pct, it.state = 100, f"Selesai ({dest.parent})"
        except InterruptedError:
            it.state = "Dibatalkan"
        except Exception as e:  # noqa: BLE001
            it.state = f"Gagal: {str(e)[:60]}"
        finally:
            if part is not None and part.exists():
                part.unlink(missing_ok=True)
            self.refresh(it)

    # --------------------------------------------------------- pencarian
    def search(self):
        q = self.query.text.strip()
        if not q:
            return
        self.say(f"Mencari '{q}'...")
        threading.Thread(target=self._search_thread, args=(q,), daemon=True).start()

    def _search_thread(self, q):
        try:
            r = requests.get(
                "https://archive.org/advancedsearch.php",
                params={"q": f"({q}) AND mediatype:audio", "fl[]": ["identifier", "title", "creator"],
                        "rows": 30, "page": 1, "output": "json", "sort[]": "downloads desc"},
                headers=HEADERS, timeout=20)
            r.raise_for_status()
            docs = r.json().get("response", {}).get("docs", [])
            Clock.schedule_once(lambda _dt: self._show_results(docs))
        except Exception as e:  # noqa: BLE001
            self.say(f"Pencarian gagal: {str(e)[:60]}")

    def _show_results(self, docs):
        self.results.clear_widgets()
        for d in docs:
            creator = d.get("creator", "")
            if isinstance(creator, list):
                creator = ", ".join(creator)
            title = escape_markup(str(d.get("title", "(tanpa judul)")))
            b = Button(text=f"{title}\n[size=12sp]{escape_markup(str(creator))}[/size]", markup=True,
                       halign="left", valign="middle", shorten=True, shorten_from="right",
                       size_hint_y=None, height=dp(56))
            b.bind(size=lambda w, _s: setattr(w, "text_size", (w.width - dp(16), w.height)))
            ident = d.get("identifier", "")
            b.bind(on_release=lambda _w, i=ident: self._pick_result(i))
            self.results.add_widget(b)
        self.say(f"{len(docs)} hasil. Ketuk satu untuk menambah semua trek-nya." if docs else "Tidak ada hasil.")

    def _pick_result(self, ident):
        priority = PRIORITY_SMALL if self.quality.state == "down" else PRIORITY_HIGH
        self.say("Mengambil daftar trek...")
        threading.Thread(target=self._tracks_thread, args=(ident, priority), daemon=True).start()

    def _tracks_thread(self, ident, priority):
        try:
            r = requests.get(f"https://archive.org/metadata/{quote(ident)}", headers=HEADERS, timeout=20)
            r.raise_for_status()
            groups = {}
            for f in r.json().get("files", []):
                name = f.get("name", "")
                ext = Path(name).suffix.lower()
                if ext in AUDIO_EXT:
                    groups.setdefault(str(Path(name).with_suffix("")), {})[ext] = name
            picks = []
            for _stem, exts in sorted(groups.items()):
                picks.append(next((exts[e] for e in priority if e in exts), next(iter(exts.values()))))
            if not picks:
                self.say("Item ini tidak punya file audio.")
                return
            pairs = [(f"https://archive.org/download/{quote(ident)}/{quote(n)}", Path(n).name) for n in picks]

            def _add(_dt):
                n = self.add_items(pairs)
                self.say(f"{n} trek ditambahkan. Tekan 'Mulai semua'.")
            Clock.schedule_once(_add)
        except Exception as e:  # noqa: BLE001
            self.say(f"Gagal mengambil trek: {str(e)[:60]}")


if __name__ == "__main__":
    AudioApp().run()
