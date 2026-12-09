"""Смоук-тест графического интерфейса.

Требует доступного X-дисплея; запускает реальное окно, прогоняет цепочку
«Обрезка → Громкость → Скорость → Конвертация» и проверяет результат.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HAS_DISPLAY = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

if HAS_DISPLAY:
    try:
        import tkinter as tk  # noqa: F401
    except ImportError:
        HAS_DISPLAY = False

if HAS_DISPLAY:
    import main as app_mod
    import ffmpeg_engine as eng


@unittest.skipUnless(HAS_DISPLAY, "нет графического дисплея")
class TestGui(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffmw_gui_")
        self.source = os.path.join(self.tmp, "clip.mp4")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=4",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
             "-shortest", self.source],
            check=True, capture_output=True, stdin=subprocess.DEVNULL)
        self.root = tk.Tk()  # type: ignore[name-defined]
        self.ui = app_mod.App(self.root)
        self.ui.pack(fill="both", expand=True)
        self.root.update()

    def tearDown(self):
        self.ui.cancel()
        if self.ui.worker and self.ui.worker.is_alive():
            self.ui.worker.join(timeout=10)
        for row in getattr(self.ui, "download_rows", []):
            row.cancel_event.set()
            if row.worker and row.worker.is_alive():
                row.worker.join(timeout=10)
        self.ui.shutdown()
        self.root.destroy()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait(self, timeout: float = 90.0) -> None:
        """Крутится в event loop, пока фоновая обработка не завершится."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.root.update()
            downloading = any(row.worker and row.worker.is_alive()
                              for row in getattr(self.ui, "download_rows", []))
            if not (self.ui.worker and self.ui.worker.is_alive()) and not downloading:
                time.sleep(0.2)
                self.root.update()
                return
            time.sleep(0.1)
        self.fail("обработка не завершилась за отведённое время")

    def tools(self):
        return [row.var.get() for row in self.ui.rows]

    def test_starts_with_single_row(self):
        """По умолчанию видна одна строка — окно не разъезжается в высоту."""
        self.assertEqual(len(self.ui.rows), 1)
        self.assertEqual(self.tools()[0], "Обрезка")

    def test_plus_button_adds_row(self):
        self.ui._add_row()
        self.assertEqual(len(self.ui.rows), 2)
        self.assertEqual(self.ui.rows[1].var.get(), app_mod.EMPTY_TOOL)
        self.assertEqual(self.ui.rows[1].title.cget("text"), "Инструмент 2:")

    def test_minus_button_removes_own_row(self):
        self.ui._add_row()
        second = self.ui.rows[1]
        second.var.set("Громкость")
        self.assertIsNotNone(second.remove_btn, "у добавленной строки нет «−»")
        self.ui._remove_row(second)
        self.assertEqual(len(self.ui.rows), 1)
        # Базовая строка не пострадала.
        self.assertEqual(self.tools(), ["Обрезка"])

    def test_first_row_has_no_minus_button(self):
        self.assertIsNone(self.ui.rows[0].remove_btn)

    def test_cannot_remove_last_row(self):
        self.ui._remove_row(self.ui.rows[0])
        self.assertEqual(len(self.ui.rows), 1)

    def test_row_numbers_renumbered_after_removal(self):
        for _ in range(3):
            self.ui._add_row()
        self.assertEqual(len(self.ui.rows), 4)
        self.ui._remove_row(self.ui.rows[1])
        self.assertEqual([r.title.cget("text") for r in self.ui.rows],
                         ["Инструмент 1:", "Инструмент 2:", "Инструмент 3:"])
        self.assertEqual([r.index for r in self.ui.rows], [0, 1, 2])

    def test_plus_disabled_at_limit(self):
        while len(self.ui.rows) < app_mod.MAX_ROWS:
            self.ui._add_row()
        self.ui._add_row()
        self.assertEqual(len(self.ui.rows), app_mod.MAX_ROWS)
        self.assertEqual(str(self.ui._add_row_btn["state"]), "disabled")

    def test_new_row_knows_source_streams(self):
        """Строка, добавленная после выбора файла, получает его дорожки."""
        self.ui.source_var.set(self.source)
        self.ui._inspect_source(self.source)
        audio_only = os.path.join(self.tmp, "only.mp3")
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        audio_only], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        self.ui._inspect_source(audio_only)
        self.ui._add_row()
        combo = self.ui.rows[1].combo_video_quality["Обрезка"]
        self.assertEqual(str(combo["state"]), "disabled")

    def test_switching_tool_shows_matching_frame(self):
        row = self.ui.rows[0]
        self.assertTrue(row.frames["Обрезка"].winfo_ismapped())
        row.var.set("Скорость")
        self.root.update()
        self.assertFalse(row.frames["Обрезка"].winfo_ismapped())
        self.assertTrue(row.frames["Скорость"].winfo_ismapped())

    def test_convert_frame_lists_video_and_audio_formats(self):
        values = self.ui.rows[0].frames["Конвертация"]
        combo = values.winfo_children()[1]
        self.assertIn("mp4", combo["values"])
        self.assertIn("mp3", combo["values"])
        self.assertIn(app_mod.AUDIO_ONLY_CHOICE, combo["values"])

    def test_audio_only_choice_disables_video_quality(self):
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        row.fmt.set(app_mod.AUDIO_ONLY_CHOICE)
        self.root.update()
        self.assertEqual(str(row.combo_video_quality["Конвертация"]["state"]),
                         "disabled")
        self.assertEqual(str(row.combo_audio_quality["Конвертация"]["state"]),
                         "readonly")

    def test_audio_only_choice_builds_empty_format(self):
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        row.fmt.set(app_mod.AUDIO_ONLY_CHOICE)
        step = row.build_step()
        self.assertEqual(step.fmt, eng.AUDIO_ONLY_FORMAT)

    def test_audio_only_choice_keeps_target_extension(self):
        """Режим «только звук» контейнер не меняет: .mp4 остаётся .mp4."""
        self.ui.source_var.set(self.source)
        self.ui._inspect_source(self.source)
        self.root.update()
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        row.fmt.set(app_mod.AUDIO_ONLY_CHOICE)
        self.root.update()
        self.assertTrue(self.ui.target_var.get().endswith("_out.mp4"),
                        self.ui.target_var.get())

    def test_audio_only_choice_strips_video_from_file(self):
        """Реальный прогон: на выходе не должно быть видеопотока."""
        self.ui.source_var.set(self.source)
        self.ui._inspect_source(self.source)
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        row.fmt.set(app_mod.AUDIO_ONLY_CHOICE)
        self.root.update()
        target = os.path.join(self.tmp, "sound.mp4")
        self.ui.target_var.set(target)
        self.ui.start()
        self.wait()
        self.assertTrue(os.path.isfile(target),
                        msg="\n".join(self.ui.log_text.get("1.0", "end").splitlines()[-6:]))
        streams = eng.probe_streams(target)
        self.assertFalse(streams.has_video)
        self.assertTrue(streams.has_audio)

    def test_run_button_disabled_without_source(self):
        self.assertEqual(str(self.ui.run_btn["state"]), "disabled")
        self.ui.source_var.set(self.source)
        self.ui._update_run_state()
        self.assertEqual(str(self.ui.run_btn["state"]), "normal")

    def test_target_extension_follows_conversion(self):
        self.ui.source_var.set(self.source)
        self.ui._inspect_source(self.source)
        self.root.update()
        self.assertTrue(self.ui.target_var.get().endswith(".mp4"),
                        self.ui.target_var.get())
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        row.fmt.set("mp3")
        self.root.update()
        self.assertTrue(self.ui.target_var.get().endswith("_out.mp3"),
                        self.ui.target_var.get())
        # ручная правка пути больше не перезаписывается
        self.ui.target_var.set(os.path.join(self.tmp, "my.mp4"))
        self.root.update()
        row.fmt.set("mkv")
        self.root.update()
        self.assertEqual(self.ui.target_var.get(), os.path.join(self.tmp, "my.mp4"))

    def test_full_chain(self):
        self.ui.source_var.set(self.source)
        self.ui._inspect_source(self.source)
        self.assertIn("видео + аудио", self.ui.info_var.get())

        rows = self.ui.rows
        for _ in range(3):
            self.ui._add_row()
        rows[0].var.set("Обрезка")
        rows[0].trim_start.delete(0, "end")
        rows[0].trim_start.insert(0, "0:00:01")
        rows[0].trim_end.delete(0, "end")
        rows[0].trim_end.insert(0, "0:00:03")
        rows[1].var.set("Громкость")
        rows[1].volume.set("200%")
        rows[2].var.set("Скорость")
        rows[2].speed.set("2")
        rows[3].var.set("Конвертация")
        rows[3].fmt.set("mkv")
        rows[3].video_quality["Конвертация"].set("Среднее")
        rows[3].audio_quality["Конвертация"].set("Низкое")
        self.root.update()

        steps = self.ui._collect_steps()
        self.assertEqual([type(s).__name__ for s in steps],
                         ["TrimStep", "VolumeStep", "SpeedStep", "ConvertStep"])

        target = os.path.join(self.tmp, "result.mkv")
        self.ui.target_var.set(target)
        self.ui.start()
        self.wait()
        self.assertTrue(os.path.isfile(target),
                        msg="\n".join(self.ui.log_text.get("1.0", "end").splitlines()[-6:]))
        size = os.path.getsize(target)
        self.assertGreater(size, 1000)

    def test_invalid_input_shows_error_not_crash(self):
        self.ui.source_var.set(self.source)
        row = self.ui.rows[0]
        row.var.set("Обрезка")
        row.trim_start.delete(0, "end")
        row.trim_start.insert(0, "5")
        row.trim_end.delete(0, "end")
        row.trim_end.insert(0, "1")
        self.ui.target_var.set(os.path.join(self.tmp, "bad.mkv"))

        shown = []
        original = app_mod.messagebox.showerror
        app_mod.messagebox.showerror = lambda *a, **k: shown.append(a)
        try:
            self.ui.start()
        finally:
            app_mod.messagebox.showerror = original
        self.assertTrue(shown, "ошибка не показана")
        self.assertIsNone(self.ui.worker)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "bad.mkv")))

    def test_concat_row_tracks_added_files(self):
        self.ui._add_row()
        row = self.ui.rows[1]
        row.var.set("Склеивание")
        self.root.update()
        # сначала видна только кнопка «+»
        self.assertEqual(len(row.picker_frame.winfo_children()), 1)
        row._add()
        self.assertEqual(len(row.picker_frame.winfo_children()), 2)
        row.extra_files[0] = self.source
        row._refresh_files()
        self.root.update()
        self.assertIn("clip.mp4", row.file_label.cget("text"))
        # «+» добавляет ещё одну кнопку выбора
        row._add()
        self.assertEqual(len(row.picker_frame.winfo_children()), 3)
        row._remove(0)
        self.assertEqual(row.extra_files, [""])

    def test_concat_step_skips_empty_slots(self):
        self.ui._add_row()
        row = self.ui.rows[1]
        row.var.set("Склеивание")
        row._add()
        step = row.build_step()
        self.assertEqual(step.files, [])

    # ------------------------------------------------------------ прокрутка
    def test_scroll_area_exists(self):
        """Верхняя часть окна живёт в canvas с ползунком справа."""
        self.assertIsInstance(self.ui._canvas, tk.Canvas)
        self.assertEqual(str(self.ui._vscroll.cget("orient")), "vertical")

    def test_scrollregion_grows_with_tool_rows(self):
        """Чем больше инструментов, тем выше прокручиваемая область."""
        self.root.update()
        before = self.ui._canvas.bbox("all")[3]
        for _ in range(6):
            self.ui._add_row()
        self.root.update()
        after = self.ui._canvas.bbox("all")[3]
        self.assertGreater(after, before,
                           "область прокрутки не выросла вместе с инструментами")

    def test_mousewheel_scrolls_page(self):
        """Колесо над обычным полем прокручивает страницу."""
        self.root.geometry("900x400")
        for _ in range(8):
            self.ui._add_row()
        self.root.update()
        self.ui._canvas.yview_moveto(0.0)
        self.root.update()
        start = self.ui._canvas.yview()[0]
        self.ui._on_mousewheel(type("E", (), {
            "widget": self.ui.rows[0].combo, "delta": -120, "num": 0})())
        self.root.update()
        self.assertGreater(self.ui._canvas.yview()[0], start,
                           "колесо не прокрутило страницу")

    def test_mousewheel_inside_log_does_not_scroll_page(self):
        """Над журналом колесо листает журнал, а не всю страницу."""
        self.root.geometry("900x400")
        for _ in range(8):
            self.ui._add_row()
        self.root.update()
        self.ui._canvas.yview_moveto(0.5)
        self.root.update()
        position = self.ui._canvas.yview()[0]
        self.ui._on_mousewheel(type("E", (), {
            "widget": self.ui.log_text, "delta": -120, "num": 0})())
        self.root.update()
        self.assertEqual(self.ui._canvas.yview()[0], position)

    def test_scroll_region_not_moved_when_nothing_to_scroll(self):
        """Если содержимое помещается целиком, колесо ничего не сдвигает."""
        self.root.geometry("1200x1400")
        self.root.update()
        if self.ui._canvas.yview()[1] < 1.0:
            self.skipTest("содержимое всё равно не помещается")
        self.ui._on_mousewheel(type("E", (), {
            "widget": self.ui.rows[0].combo, "delta": -120, "num": 0})())
        self.root.update()
        self.assertEqual(self.ui._canvas.yview()[0], 0.0)

    # ------------------------------------------------- кнопка «Вставить» (4)
    def test_paste_button_sits_between_entry_and_search(self):
        """Порядок в строке: поле пути → «Вставить» → «Поиск…»."""
        box = self.ui.source_var_entry.master
        buttons = {}
        for child in box.winfo_children():
            if isinstance(child, app_mod.ttk.Button):
                buttons[child.cget("text")] = child
        self.assertIn("Вставить", buttons)
        self.assertEqual(int(buttons["Вставить"].grid_info()["column"]), 1)
        self.assertEqual(int(buttons["Поиск…"].grid_info()["column"]), 2)

    def test_paste_source_puts_path_into_field(self):
        """Путь из буфера подставляется и сразу распознаётся ffprobe."""
        self.ui.clipboard_clear()
        self.ui.clipboard_append(self.source)
        self.ui.paste_source()
        self.assertEqual(self.ui.source_var.get(), self.source)
        self.root.update()
        self.ui._inspect_source(self.source)
        self.assertIn("видео + аудио", self.ui.info_var.get())

    def test_paste_source_strips_file_uri(self):
        """Файловый менеджер кладёт file:///… — нужен обычный путь."""
        uri = "file://" + self.source.replace(" ", "%20")
        self.ui.clipboard_clear()
        self.ui.clipboard_append(uri)
        self.ui.paste_source()
        self.assertEqual(self.ui.source_var.get(), self.source)

    def test_paste_source_ignores_empty_clipboard(self):
        """Пустой буфер не должен ничего менять и не должен падать."""
        self.ui.source_var.set("/tmp/keep.mp4")

        def _empty():
            raise tk.TclError("буфер пуст")

        original = self.ui.master.clipboard_get
        self.ui.master.clipboard_get = _empty
        try:
            self.ui.paste_source()
        finally:
            self.ui.master.clipboard_get = original
        self.assertEqual(self.ui.source_var.get(), "/tmp/keep.mp4")

    def test_clean_pasted_path_variants(self):
        """Разные формы вставленного текста сводятся к одному пути."""
        clean = app_mod.App._clean_pasted_path
        self.assertEqual(clean("  /a.mp4\n/b.mp4  "), "/a.mp4")
        self.assertEqual(clean("'/home/u/my clip.mp4'"), "/home/u/my clip.mp4")
        self.assertEqual(clean("file:///tmp/a%20b.mp4"), "/tmp/a b.mp4")
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("/plain/path.mkv"), "/plain/path.mkv")
    def test_paned_window_holds_two_panes(self):
        """Панели и журнал живут в вертикальном Panedwindow."""
        self.assertIsInstance(self.ui._paned, app_mod.ttk.Panedwindow)
        self.assertEqual(str(self.ui._paned.cget("orient")), "vertical")
        self.assertEqual(len(self.ui._paned.panes()), 2)

    def test_log_default_height_is_five_lines(self):
        """По умолчанию журнал показывает ровно LOG_DEFAULT_LINES строк."""
        self.assertEqual(app_mod.LOG_DEFAULT_LINES, 5)
        self.assertEqual(int(self.ui.log_text.cget("height")), 5)

    def test_sash_can_be_moved(self):
        """Разделитель перетаскивается — высота журнала меняется."""
        self.root.geometry("900x700")
        self.root.update()
        self.ui._init_sash()
        self.root.update()
        before_sash = self.ui._paned.sashpos(0)
        before_log = self.ui.log_text.winfo_height()

        self.ui._paned.sashpos(0, max(60, before_sash - 120))
        self.root.update()
        after_sash = self.ui._paned.sashpos(0)
        after_log = self.ui.log_text.winfo_height()

        self.assertNotEqual(before_sash, after_sash,
                            "разделитель не сдвинулся")
        self.assertGreater(after_log, before_log,
                           "журнал не вырос вместе с разделителем")

    def test_initial_sash_gives_log_about_five_lines(self):
        """Стартовая позиция разделителя соответствует пяти строкам журнала."""
        self.root.geometry("900x760")
        self.root.update()
        self.ui._init_sash()
        self.root.update()
        line = self.ui._log_line_height()
        # Журнал должен занимать примерно 5 строк текста плюс рамку/заголовок.
        self.assertLess(abs(self.ui.log_text.winfo_height()
                            - line * app_mod.LOG_DEFAULT_LINES), line * 4,
                        self.ui.log_text.winfo_height())

    # ------------------------------------------------- панель «Скачать по ссылке»
    def test_download_panel_has_rows(self):
        """По умолчанию видна одна строка скачивания, есть кнопка «+»."""
        self.assertEqual(len(self.ui.download_rows), 1)
        self.assertIsNotNone(self.ui._add_download_btn)

    def test_add_download_row(self):
        """Кнопка «+» добавляет строку, «×» — убирает."""
        self.ui._add_download_row()
        self.assertEqual(len(self.ui.download_rows), 2)
        self.assertEqual(self.ui.download_rows[1].title.cget("text"),
                         "Ссылка 2:")
        # У добавленной строки есть кнопка «×»
        self.assertIsNotNone(self.ui.download_rows[1].remove_btn)
        # У первой — нет
        self.assertIsNone(self.ui.download_rows[0].remove_btn)
        self.ui._remove_download_row(self.ui.download_rows[1])
        self.assertEqual(len(self.ui.download_rows), 1)

    def test_download_row_has_no_audio_controls(self):
        """Формат и качество звука задаёт сайт — отдельных полей больше нет."""
        for name in ("download_audio_fmt_var", "download_audio_fmt_combo",
                     "download_audio_quality_var", "download_audio_quality_combo"):
            self.assertFalse(hasattr(self.ui, name), name)

    def test_download_formats_include_video_and_audio(self):
        row = self.ui.download_rows[0]
        values = list(row.variant_combo["values"])
        self.assertIn(eng.DOWNLOAD_BEST, values)

    def test_download_result_becomes_source_file(self):
        """Скачанный файл должен подставиться в поле «Исходный файл»."""
        downloaded = os.path.join(self.tmp, "from_net.mp4")
        shutil.copyfile(self.source, downloaded)
        row = self.ui.download_rows[0]
        job = eng.DownloadRow(url="http://x", output_path=downloaded,
                              status="done", downloaded_path=downloaded)
        # Сообщение кладём в очередь как это делает рабочий поток строки.
        self.ui._active_downloads = 1
        self.ui.log_queue.put(("download_row", row, job))
        self.ui._drain_log()
        self.assertEqual(self.ui.source_var.get(), downloaded)
        self.assertIn("загружен", self.ui.info_var.get())

    def test_download_row_error_without_crash(self):
        """Ошибка движка показывается в статусе строки, а не роняет окно."""
        shown = []
        original = app_mod.messagebox.showerror
        app_mod.messagebox.showerror = lambda *a, **k: shown.append(a)
        original_run = eng.run_download_row
        def _throw(row, *a, **k):
            row.status = "error"
            row.error = "yt-dlp не установлен"
            return row
        eng.run_download_row = _throw
        try:
            row = self.ui.download_rows[0]
            row.url_var.set("https://vk.com/video1")
            row.target_var.set(os.path.join(self.tmp, "x.mp4"))
            row.start_download()
            self.wait(timeout=15)
        finally:
            eng.run_download_row = original_run
            app_mod.messagebox.showerror = original
        self.assertTrue(shown, "ошибка не показана")
        self.assertIn("yt-dlp", shown[0][1])
        self.assertEqual(str(row.download_btn["text"]), "Скачать")

    def test_all_tools_share_same_video_quality_values(self):
        """Все инструменты берут список из своего профиля, профиль — из движка."""
        row = self.ui.rows[0]
        for tool in app_mod.TOOLS:
            if tool not in row.combo_video_quality:
                # У «Записи звука» нет выбора качества: параметры кодирования
                # задаёт сам инструмент.
                continue
            combo = row.combo_video_quality[tool]
            profile = row.video_profile[tool]
            self.assertEqual(list(combo["values"]), list(profile.choices()),
                             f"{tool}: {list(combo['values'])}")

    def test_four_tools_use_base_video_profile(self):
        """«Громкость» — единственный инструмент со своим профилем видео."""
        row = self.ui.rows[0]
        for tool in app_mod.TOOLS:
            if tool not in row.video_profile:
                continue
            profile = row.video_profile[tool]
            expected = (eng.VolumeVideoQuality if tool == "Громкость"
                        else eng.VideoQuality)
            self.assertIs(profile, expected, tool)

    def test_all_tools_share_same_audio_quality_values(self):
        """Все инструменты берут список из AudioQuality.choices()."""
        row = self.ui.rows[0]
        expected = list(eng.AudioQuality.choices())
        for tool in app_mod.TOOLS:
            if tool not in row.combo_audio_quality:
                continue
            combo = row.combo_audio_quality[tool]
            self.assertEqual(list(combo["values"]), expected,
                             f"{tool}: {list(combo['values'])}")

    def test_volume_video_values_is_volume_profile(self):
        """У «Громкости» профиль VolumeVideoQuality (без «Без видео»)."""
        row = self.ui.rows[0]
        combo = row.combo_video_quality["Громкость"]
        self.assertNotIn(eng.NO_VIDEO, list(combo["values"]))
        self.assertIn(eng.COPY_QUALITY, list(combo["values"]))

    def test_video_values_parameter_removed(self):
        """video_values больше не существует — единый источник в движке."""
        import inspect
        sig = inspect.signature(
            self.ui.rows[0]._add_quality_controls)
        self.assertNotIn("video_values", sig.parameters)
        self.assertNotIn("video_default", sig.parameters)

    # ------------------------------------------- доступность по дорожкам
    def _make_audio_source(self) -> str:
        path = os.path.join(self.tmp, "only_audio.mp3")
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        path], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return path

    def _make_video_only_source(self) -> str:
        path = os.path.join(self.tmp, "only_video.mp4")
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i",
                        "testsrc=size=160x120:rate=10:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return path

    def test_video_source_offers_no_video(self):
        self.ui._inspect_source(self.source)
        row = self.ui.rows[0]
        values = list(row.combo_video_quality["Обрезка"]["values"])
        self.assertIn(eng.NO_VIDEO, values)
        self.assertIn(eng.NO_AUDIO, list(
            row.combo_audio_quality["Обрезка"]["values"]))

    def test_audio_source_drops_no_video_option(self):
        """В аудиофайле видеодорожки нет — «Без видео» бессмыслен."""
        self.ui._inspect_source(self._make_audio_source())
        row = self.ui.rows[0]
        values = list(row.combo_video_quality["Обрезка"]["values"])
        self.assertNotIn(eng.NO_VIDEO, values)
        self.assertEqual(str(row.combo_video_quality["Обрезка"]["state"]),
                         "disabled")

    def test_audio_source_keeps_quality_list_usable(self):
        """Список выключен, но значения в нём остаются корректными."""
        self.ui._inspect_source(self._make_audio_source())
        row = self.ui.rows[0]
        values = list(row.combo_audio_quality["Обрезка"]["values"])
        self.assertIn(eng.COPY_QUALITY, values)

    def test_video_only_source_drops_no_audio_option(self):
        self.ui._inspect_source(self._make_video_only_source())
        row = self.ui.rows[0]
        self.assertNotIn(eng.NO_AUDIO,
                         list(row.combo_audio_quality["Обрезка"]["values"]))
        self.assertEqual(str(row.combo_audio_quality["Обрезка"]["state"]),
                         "disabled")

    def test_volume_controls_disabled_without_audio(self):
        """Без аудиодорожки менять громкость нечего — гасим поле и пресеты."""
        self.ui._inspect_source(self._make_video_only_source())
        row = self.ui.rows[0]
        self.assertEqual(str(row.volume_entry["state"]), "disabled")
        for button in row.volume_presets:
            self.assertEqual(str(button["state"]), "disabled")

    def test_volume_controls_enabled_with_audio(self):
        self.ui._inspect_source(self.source)
        row = self.ui.rows[0]
        self.assertEqual(str(row.volume_entry["state"]), "normal")
        for button in row.volume_presets:
            self.assertEqual(str(button["state"]), "normal")

    # ------------------------------------------------- запись звука
    def test_record_tool_is_in_choices(self):
        self.assertIn("Запись звука", app_mod.TOOL_CHOICES)

    def test_record_builds_step_with_defaults(self):
        """По умолчанию — автостоп по тишине, порог -50 dB, выдержка 2 с."""
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        step = row.build_step()
        self.assertIsInstance(step, eng.RecordStep)
        self.assertEqual(step.mode, eng.RECORD_MODE_SILENCE)
        self.assertEqual(step.silence_db, -50.0)
        self.assertEqual(step.silence_seconds, 2.0)

    def test_record_manual_mode_builds_manual_step(self):
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        row.record_silence.set(False)
        step = row.build_step()
        self.assertEqual(step.mode, eng.RECORD_MODE_MANUAL)

    def test_record_silence_fields_disabled_in_manual_mode(self):
        """Порог и выдержка нужны только для автостопа."""
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        row.record_silence.set(False)
        row._sync_record_mode()
        self.assertEqual(str(row.record_db_entry["state"]), "disabled")
        self.assertEqual(str(row.record_hold_entry["state"]), "disabled")
        row.record_silence.set(True)
        row._sync_record_mode()
        self.assertEqual(str(row.record_db_entry["state"]), "normal")
        self.assertEqual(str(row.record_hold_entry["state"]), "normal")

    def test_record_step_has_no_quality_lists(self):
        """У записи нет выбора качества — его задаёт сам инструмент."""
        row = self.ui.rows[0]
        self.assertNotIn("Запись звука", row.video_quality)
        self.assertNotIn("Запись звука", row.audio_quality)

    def test_record_source_list_filled_from_system(self):
        row = self.ui.rows[0]
        values = list(row.record_source_combo["values"])
        self.assertEqual(values, eng.list_monitor_sources())

    def test_record_unavailable_disables_source_combo(self):
        """Без звуковой системы выбирать нечего — гасим и список, и запись."""
        row = self.ui.rows[0]
        original = eng.list_monitor_sources
        eng.list_monitor_sources = lambda: []
        try:
            row._refresh_record_sources()
            self.assertFalse(row.record_available)
            self.assertEqual(str(row.record_source_combo["state"]),
                             "disabled")
            # Кнопка тоже гаснет: рабочая на вид кнопка, которая сразу
            # выдаёт ошибку, — худший вариант из возможных.
            self.assertEqual(str(row.record_btn["state"]), "disabled")
            self.assertIn("Запись недоступна", str(row.record_hint["text"]))
        finally:
            eng.list_monitor_sources = original
            row._refresh_record_sources()

    def test_record_available_clears_hint(self):
        row = self.ui.rows[0]
        if not row.record_available:
            self.skipTest("нет звуковой системы")
        self.assertEqual(str(row.record_btn["state"]), "normal")
        self.assertEqual(str(row.record_hint["text"]), "")

    def test_record_status_shows_level(self):
        """Уровень виден при записи — иначе тишину замечают только в конце."""
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        row.set_recording(True, "● идёт запись…")
        row.set_level(-18.4)
        text = str(row.record_status["text"])
        self.assertIn("запись", text)
        self.assertIn("-18 дБ", text)
        row.set_level(float("-inf"))
        self.assertIn("тишина", str(row.record_status["text"]))
        row.set_recording(False, "")

    def test_record_rejects_bad_threshold(self):
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        row.record_db.set("громко")
        with self.assertRaises(eng.EngineError):
            row.build_step()

    def test_record_has_start_and_stop_buttons(self):
        """Запись нельзя поставить в очередь — у неё свои кнопки."""
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        self.assertEqual(str(row.record_btn["text"]), "● Начать запись")
        self.assertEqual(str(row.record_stop_btn["text"]), "■ Стоп")
        self.assertEqual(str(row.record_btn["state"]), "normal")
        self.assertEqual(str(row.record_stop_btn["state"]), "disabled")

    def test_record_buttons_toggle_during_recording(self):
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        row.set_recording(True, "● идёт запись…")
        self.assertEqual(str(row.record_btn["state"]), "disabled")
        self.assertEqual(str(row.record_stop_btn["state"]), "normal")
        self.assertIn("запись", str(row.record_status["text"]))
        row.set_recording(False, "")
        self.assertEqual(str(row.record_btn["state"]), "normal")
        self.assertEqual(str(row.record_stop_btn["state"]), "disabled")
        self.assertEqual(str(row.record_status["text"]), "")

    def test_record_target_uses_mp3(self):
        """Цель с видео-расширением превращается в mp3, а не отвергается."""
        row = self.ui.rows[0]
        self.ui.target_var.set(os.path.join(self.tmp, "result.mp4"))
        self.assertTrue(self.ui._record_target(row).endswith(".mp3"))

    def test_record_target_keeps_audio_extension(self):
        row = self.ui.rows[0]
        target = os.path.join(self.tmp, "voice.wav")
        self.ui.target_var.set(target)
        self.assertEqual(self.ui._record_target(row), target)

    def test_stop_without_recording_is_safe(self):
        """«Стоп» без активной записи ничего не ломает."""
        self.ui.stop_recording()
        self.assertIsNone(self.ui.record_row)

    def test_record_row_resets_after_recording(self):
        """После записи строка освобождается — иначе запись повторится.

        Если оставить «Запись звука» в цепочке, «Преобразовать» запустит
        запись заново вместо обработки только что записанного файла.
        """
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        self.ui._reset_record_row()
        self.assertEqual(row.var.get(), app_mod.EMPTY_TOOL)

    def test_chain_after_recording_has_no_record_step(self):
        row = self.ui.rows[0]
        row.var.set("Запись звука")
        self.ui._reset_record_row()
        self.ui._add_row()
        self.ui.rows[1].var.set("Обрезка")
        steps = self.ui._collect_steps()
        self.assertEqual([type(s).__name__ for s in steps], ["TrimStep"])

    def test_selected_option_removed_falls_back_to_default(self):
        """Выбранное значение исчезло из списка — сброс, а не «висящее»."""
        row = self.ui.rows[0]
        row.video_quality["Обрезка"].set(eng.NO_VIDEO)
        self.ui._inspect_source(self._make_audio_source())
        self.assertIn(row.video_quality["Обрезка"].get(),
                      list(row.combo_video_quality["Обрезка"]["values"]))
        self.assertEqual(row.video_quality["Обрезка"].get(),
                         eng.VideoQuality.default)

    def test_audio_only_choice_drops_no_video_from_values(self):
        """Режим «убрать видео» — видеодорожки на выходе не будет."""
        row = self.ui.rows[0]
        row.var.set("Конвертация")
        self.ui._inspect_source(self.source)
        row.fmt.set(app_mod.AUDIO_ONLY_CHOICE)
        self.root.update()
        self.assertNotIn(eng.NO_VIDEO,
                         list(row.combo_video_quality["Конвертация"]["values"]))

    def test_convert_hint_explains_difference(self):
        """Подсказка обязана различать «убрать» и «заменить чёрным»."""
        text = app_mod.RowPanel._convert_hint_text()
        self.assertIn(eng.NO_VIDEO, text)
        self.assertIn("удалить", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
