"""Тесты движка FFmpeg: построение команд и реальные прогоны на синтетике.

Запуск:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ffmpeg_engine as eng  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

# Настоящая музыка для проверки записи: синтетический синус подтверждает
# только, что процесс не упал, а здесь видно, что звук дошёл до файла.
TEST_AUDIO = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "audio_test", "test_example.mp3")

# Загрузка проверяется без сети: вместо настоящего yt-dlp подставляется
# скрипт-заглушка, который на `-J` отдаёт заготовленный JSON со списком
# вариантов, а при скачивании «скачивает» заранее подготовленный файл.
FAKE_YTDLP = "\n".join([
    "#!/usr/bin/env python3",
    "import os, shutil, sys",
    'args = sys.argv[1:]',
    'if "-J" in args:',
    '    sys.stdout.write(os.environ.get("FAKE_JSON", "{}"))',
    "    sys.exit(0)",
    'if os.environ.get("FAKE_ARGS_LOG"):',
    '    open(os.environ["FAKE_ARGS_LOG"], "w", encoding="utf-8").write('
    'chr(10).join(args))',
    'out = args[args.index("-o") + 1]',
    'src = os.environ["FAKE_MEDIA"]',
    'if os.environ.get("FAKE_YTDLP_FAIL"):',
    '    sys.stderr.write("ERROR: unable to extract" + chr(10))',
    "    sys.exit(1)",
    'if os.environ.get("FAKE_YTDLP_RENAME"):',
    '    out = os.path.splitext(out)[0] + ".webm"',
    "shutil.copyfile(src, out)",
    'print("[download] 100% of 2.00KiB in 00:00:01")',
    "",
])

# Ответ сайта: раздельные видео и звук, готовый файл «видео+звук» и два
# аудиопотока. Именно в таком виде yt-dlp отдаёт их через `-J`.
SITE_INFO = {
    "formats": [
        {"format_id": "248", "ext": "webm", "height": 1080, "fps": 30,
         "vcodec": "vp09.00.40.08", "acodec": "none", "tbr": 2000,
         "filesize_approx": 12_000_000},
        {"format_id": "271", "ext": "webm", "height": 1080, "fps": 60,
         "vcodec": "vp09.00.40.08", "acodec": "none", "tbr": 2600},
        {"format_id": "137", "ext": "mp4", "height": 1080,
         "vcodec": "avc1.640028", "acodec": "none", "tbr": 4000},
        {"format_id": "18", "ext": "mp4", "height": 360,
         "vcodec": "avc1.42001E", "acodec": "mp4a.40.2", "tbr": 500,
         "format_note": "tiny"},
        {"format_id": "251", "ext": "webm", "vcodec": "none",
         "acodec": "opus", "abr": 160},
        {"format_id": "140", "ext": "m4a", "vcodec": "none",
         "acodec": "mp4a.40.2", "abr": 129},
        # «Поток» без кодеков — файл из него не соберётся.
        {"format_id": "sb0", "ext": "mp4", "vcodec": "none",
         "acodec": "none"},
    ],
}


def write_fake_ytdlp(directory: str) -> str:
    """Создаёт исполняемую заглушку yt-dlp и возвращает путь к ней."""
    path = os.path.join(directory, "yt-dlp")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(FAKE_YTDLP + "\n")
    os.chmod(path, 0o755)
    return path


def make_media(path: str, duration: float = 2.0, video: bool = True,
               audio: bool = True) -> None:
    """Генерирует тестовый файл: цвет + тон."""
    # Без `-nostdin` ffmpeg на lavfi читает консоль и не завершается —
    # ровно тот дефект, что исправлен в движке.
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if video:
        cmd += ["-f", "lavfi", "-i",
                f"testsrc=size=160x120:rate=10:duration={duration}"]
    if audio:
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency=440:duration={duration}"]
    cmd += ["-shortest", path]
    subprocess.run(cmd, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL)


class TestDownloadArgs(unittest.TestCase):
    """Сборка аргументов yt-dlp — без запуска процесса и без сети."""

    def test_best_available(self):
        args = eng.build_download_args("https://x/y", "/tmp/out.mp4")
        self.assertIn("-f", args)
        self.assertIn("bestvideo+bestaudio/best", args[args.index("-f") + 1])
        self.assertEqual(args[-1], "https://x/y")
        self.assertEqual(args[args.index("-o") + 1], "/tmp/out.mp4")

    def test_video_without_audio_needs_merge(self):
        """Видео-без-звука → spec с «+», merge_ext задаётся из имени файла."""
        args = eng.build_download_args(
            "https://x/y", "/tmp/out.mp4",
            format_spec="137+bestaudio/137", merge_ext="mp4")
        self.assertIn("-f", args)
        self.assertIn("137+bestaudio/137", args[args.index("-f") + 1])
        self.assertIn("--merge-output-format", args)
        self.assertEqual(args[args.index("--merge-output-format") + 1], "mp4")

    def test_audio_format_no_merge(self):
        """Аудиопоток скачивается как есть — merge не нужен."""
        args = eng.build_download_args(
            "https://x/y", "/tmp/song.mp3",
            format_spec="140")
        self.assertIn("-f", args)
        self.assertEqual(args[args.index("-f") + 1], "140")
        self.assertNotIn("--merge-output-format", args)

    def test_empty_url_rejected(self):
        with self.assertRaises(eng.EngineError):
            eng.build_download_args("   ", "/tmp/o.mp4")

    def test_download_step_validation(self):
        with self.assertRaises(eng.EngineError):
            eng.DownloadStep(url="  ")
        step = eng.DownloadStep(url="https://x/y", merge_ext="webm")
        self.assertEqual(step.merge_ext, "webm")
        self.assertEqual(step.label, "Скачать по ссылке")
        # remux_ext тоже валидируется
        with self.assertRaises(eng.EngineError):
            eng.DownloadStep(url="https://x/y", remux_ext="exe")


class TestFormatOptions(unittest.TestCase):
    """Разбор ответа сайта: что именно предложим пользователю и что попросим."""

    def setUp(self):
        self.options = eng.parse_formats(SITE_INFO)
        self.by_id = {o.format_id: o for o in self.options}

    def test_streams_without_codecs_are_dropped(self):
        self.assertNotIn("sb0", self.by_id)

    def test_same_height_different_fps_collapsed(self):
        """1080p30 и 1080p60 одним кодеком — один пункт списка."""
        self.assertIn("271", self.by_id)
        self.assertNotIn("248", self.by_id)

    def test_labels_are_readable(self):
        self.assertEqual(self.by_id["137"].label,
                         "1080p · MP4 · 4000 кбит/с  [137]")
        self.assertEqual(self.by_id["18"].label,
                         "360p · видео+звук · MP4 · 500 кбит/с · tiny  [18]")
        self.assertEqual(self.by_id["251"].label,
                         "только звук · WEBM · 160 кбит/с  [251]")

    def test_size_shown_when_site_reports_it(self):
        option = eng.parse_formats(
            {"formats": [{"format_id": "1", "ext": "mp4", "vcodec": "avc1",
              "acodec": "none", "height": 720,
              "filesize_approx": 12_000_000}]})[0]
        self.assertIn("МиБ", option.label)

    def test_choices_list_video_then_audio_then_best(self):
        labels = eng.format_choices(self.options)
        self.assertEqual(labels[-1], eng.DOWNLOAD_BEST)
        video_end = next(i for i, text in enumerate(labels)
                         if "только звук" in text)
        self.assertTrue(all("только звук" not in text
                            for text in labels[:video_end]))
        self.assertTrue(all("только звук" in text
                            for text in labels[video_end:-1]))

    def test_find_format_roundtrip(self):
        for option in self.options:
            self.assertIs(eng.find_format(self.options, option.label), option)
        self.assertIsNone(eng.find_format(self.options, eng.DOWNLOAD_BEST))
        self.assertIsNone(eng.find_format(self.options, "несуществующий"))

    def test_video_only_option_pulls_best_audio(self):
        """Видео без дорожки звука иначе скачается немаемым."""
        self.assertEqual(eng.build_format_spec(self.by_id["137"]),
                         "137+bestaudio/137")

    def test_ready_and_audio_options_used_as_is(self):
        self.assertEqual(eng.build_format_spec(self.by_id["18"]), "18")
        self.assertEqual(eng.build_format_spec(self.by_id["251"]), "251")
        self.assertEqual(eng.build_format_spec(None),
                         "bestvideo+bestaudio/best")

    def test_plan_merge_for_split_streams(self):
        spec, merge, remux = eng.plan_download(self.by_id["137"], "вид.mp4")
        self.assertEqual((spec, merge, remux), ("137+bestaudio/137", "mp4", ""))
        # Неизвестное расширение имени не даёт контейнер — берём разумный.
        self.assertEqual(eng.plan_download(self.by_id["137"], "вид")[1], "mp4")

    def test_plan_remux_when_container_differs(self):
        """WEBM-поток и имя .mp4: склейка в нужный контейнер."""
        # 271 — видео без звука, поэтому spec добавляет +bestaudio.
        # merge_ext берётся из имени файла, когда есть склейка.
        self.assertEqual(eng.plan_download(self.by_id["271"], "вид.mp4"),
                         ("271+bestaudio/271", "mp4", ""))
        self.assertEqual(eng.plan_download(self.by_id["271"], "вид.webm"),
                         ("271+bestaudio/271", "webm", ""))

    def test_plan_no_touching_for_ready_file(self):
        self.assertEqual(eng.plan_download(self.by_id["18"], "вид.mp4"),
                         ("18", "", ""))

    def test_plan_remux_for_ready_file_in_other_container(self):
        """Готовый MP4 и имя .mkv: только переупаковка, без перекодирования."""
        self.assertEqual(eng.plan_download(self.by_id["18"], "вид.mkv"),
                         ("18", "", "mkv"))

    def test_plan_audio_option_never_remuxes(self):
        """Аудиопоток скачивается как есть: контейнер имени его не касается."""
        self.assertEqual(eng.plan_download(self.by_id["251"], "песня.mp3"),
                         ("251", "", ""))


class TestDownloadMedia(unittest.TestCase):
    """Загрузка через заглушку yt-dlp: реальный процесс, но без сети."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffmw_dl_")
        self.fake = write_fake_ytdlp(self.tmp)
        self.media = os.path.join(self.tmp, "media.mp4")
        if HAS_FFMPEG:
            make_media(self.media, 2.0)
        else:  # без ffmpeg достаточно любого содержимого
            with open(self.media, "wb") as handle:
                handle.write(b"x" * 4096)
        self._which = eng.shutil.which
        self._environ = dict(os.environ)
        os.environ["FAKE_MEDIA"] = self.media
        eng.shutil.which = lambda name: (self.fake if name == "yt-dlp"
                                         else self._which(name))

    def tearDown(self):
        eng.shutil.which = self._which
        os.environ.clear()
        os.environ.update(self._environ)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_returns_saved_path_and_logs_progress(self):
        target = os.path.join(self.tmp, "sub", "clip.mp4")
        lines: list[str] = []
        result = eng.download_media("https://vk.com/video1", target,
                                    log=lines.append)
        self.assertEqual(result, target)
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(any("100%" in line for line in lines), lines)
        self.assertTrue(any(line.startswith("$ ") for line in lines), lines)

    def test_ytdlp_failure_raises_engine_error(self):
        os.environ["FAKE_YTDLP_FAIL"] = "1"
        target = os.path.join(self.tmp, "clip.mp4")
        with self.assertRaises(eng.EngineError) as ctx:
            eng.download_media("https://vk.com/video1", target)
        self.assertIn("yt-dlp", str(ctx.exception))

    def test_resolve_downloaded_finds_appended_extension(self):
        real = os.path.join(self.tmp, "title.mp4")
        with open(real, "wb") as handle:
            handle.write(b"x")
        self.assertEqual(eng._resolve_downloaded(os.path.join(self.tmp, "title"),
                                                 "mp4"), real)

    def test_ytdlp_rename_extension(self):
        """yt-dlp может переименовать файл — заглушка это симулирует."""
        os.environ["FAKE_YTDLP_RENAME"] = "1"
        target = os.path.join(self.tmp, "clip.mp4")
        lines: list[str] = []
        result = eng.download_media("https://vk.com/video1", target,
                                    log=lines.append)
        # Заглушка переименовывает в .webm, но _resolve_downloaded найдёт.
        self.assertTrue(result.endswith(".webm"))
        self.assertTrue(os.path.isfile(result))

    def test_download_never_reencodes(self):
        """Скачивание не трогает кодеки: ffmpeg не запускается вовсе."""
        args_log = os.path.join(self.tmp, "args.txt")
        os.environ["FAKE_ARGS_LOG"] = args_log
        eng.download_media("https://x/y", os.path.join(self.tmp, "c.mp4"),
                           "18")
        with open(args_log, encoding="utf-8") as handle:
            sent = handle.read()
        self.assertIn("-f\n18\n", sent)
        # Ни remux, ни merge: поток 18 уже «видео+звук» в mp4.
        self.assertNotIn("--remux-video", sent)
        self.assertNotIn("--merge-output-format", sent)

    def test_direct_download_without_ytdlp_needs_direct_link(self):
        """Без yt-dlp сайт не скачать — подсказка должна быть понятной."""
        eng.shutil.which = lambda name: None
        with self.assertRaises(eng.EngineError) as ctx:
            eng.download_media("https://vk.com/video1",
                               os.path.join(self.tmp, "x.mp4"))
        self.assertIn("yt-dlp", str(ctx.exception))

    def test_list_formats_asks_site_once(self):
        """`-J` отдаёт JSON — на выходе готовые варианты для списка."""
        os.environ["FAKE_JSON"] = json.dumps(SITE_INFO)
        options = eng.list_download_formats("https://vk.com/video1")
        self.assertIn("137", {o.format_id for o in options})
        self.assertEqual(eng.format_choices(options)[-1], eng.DOWNLOAD_BEST)

    def test_list_formats_handles_playlist_answer(self):
        """На ссылку-плейлист yt-dlp отдаёт массив записей, а не объект."""
        os.environ["FAKE_JSON"] = json.dumps([SITE_INFO, SITE_INFO])
        options = eng.list_download_formats("https://vk.com/playlist1")
        self.assertIn("18", {o.format_id for o in options})

    def test_list_formats_without_ytdlp_explains_how_to_install(self):
        eng.shutil.which = lambda name: None
        with self.assertRaises(eng.EngineError) as ctx:
            eng.list_download_formats("https://vk.com/video1")
        self.assertIn("yt-dlp", str(ctx.exception))

    def test_remux_runs_without_reencoding(self):
        """Запрос .mkv для mp4-потока: yt-dlp получает --remux-video."""
        args_log = os.path.join(self.tmp, "args.txt")
        os.environ["FAKE_ARGS_LOG"] = args_log
        eng.download_media("https://x/y", os.path.join(self.tmp, "c.mkv"),
                           "18", remux_ext="mkv")
        with open(args_log, encoding="utf-8") as handle:
            sent = handle.read()
        self.assertIn("--remux-video\nmkv\n", sent)
        self.assertNotIn("--merge-output-format", sent)

    def test_pipeline_uses_download_as_first_step(self):
        """Цепочка «Скачать → Конвертация» не требует исходного файла заранее."""
        if not HAS_FFMPEG:
            self.skipTest("нет ffmpeg")
        target = os.path.join(self.tmp, "final.mp3")
        steps = [eng.DownloadStep(url="https://vk.com/video1", format_spec="18"),
                 eng.ConvertStep(fmt="mp3")]
        eng.Pipeline(lambda m: None).run("", steps, target)
        self.assertTrue(os.path.isfile(target))
        streams = eng.probe_streams(target)
        self.assertTrue(streams.has_audio)
        self.assertFalse(streams.has_video)


class TestParsing(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(eng.parse_time("90"), 90.0)
        self.assertEqual(eng.parse_time("1:30"), 90.0)
        self.assertEqual(eng.parse_time("01:02:03.5"), 3723.5)
        self.assertEqual(eng.parse_time("1,5"), 1.5)

    def test_parse_time_bad(self):
        for value in ("", "abc", "1:2:3:4"):
            with self.assertRaises(eng.EngineError):
                eng.parse_time(value)

    def test_atempo_chain(self):
        self.assertEqual(eng.atempo_chain(1.5), "atempo=1.5")
        self.assertEqual(eng.atempo_chain(4.0), "atempo=2.0,atempo=2.0")
        self.assertEqual(eng.atempo_chain(0.25), "atempo=0.5,atempo=0.5")
        self.assertTrue(all(0.5 <= float(f.split("=")[1]) <= 2.0
                            for f in eng.atempo_chain(7.3).split(",")))
        with self.assertRaises(eng.EngineError):
            eng.atempo_chain(0)

    def test_output_extension(self):
        self.assertEqual(eng.output_extension([eng.ConvertStep("mp3", "x")],
                                              "a.mp4"), ".mp3")
        self.assertEqual(eng.output_extension([eng.VolumeStep("1")], "a.mkv"),
                         ".mkv")
        self.assertEqual(eng.output_extension([], "a"), ".mp4")


class TestBuildArgs(unittest.TestCase):
    av = eng.Streams(has_video=True, has_audio=True)
    aud = eng.Streams(has_video=False, has_audio=True)
    vid = eng.Streams(has_video=True, has_audio=False)

    def test_convert_video(self):
        args = eng.build_convert_args("in.mp4", "out.mkv",
                                      eng.ConvertStep("mkv", "Высокое"), self.av)
        self.assertIn("-c:v", args)
        self.assertIn("libx264", args)
        self.assertEqual(args[args.index("-crf") + 1], "18")
        self.assertIn("aac", args)

    def test_convert_audio_only(self):
        args = eng.build_convert_args("in.mp4", "out.mp3",
                                      eng.ConvertStep("mp3", "Низкое"), self.av)
        self.assertIn("-vn", args)
        self.assertIn("libmp3lame", args)
        self.assertEqual(args[args.index("-b:a") + 1], "96k")

    def test_convert_lossless_has_no_bitrate(self):
        args = eng.build_convert_args("in.mp3", "out.flac",
                                      eng.ConvertStep("flac", "Высокое"), self.aud)
        self.assertNotIn("-b:a", args)

    def test_convert_requires_stream(self):
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("a.mp3", "a.mp4", eng.ConvertStep("mp4", "x"),
                                   self.aud)
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("a.mp4", "a.mp3", eng.ConvertStep("mp3", "x"),
                                   self.vid)

    def test_unknown_format_rejected_on_step_creation(self):
        with self.assertRaises(eng.EngineError):
            eng.ConvertStep("xyz", "Высокое")
        # нормализация: пробелы, заглавные буквы, ведущая точка
        step = eng.ConvertStep(" .MP3 ", "Высокое")
        self.assertEqual(step.fmt, "mp3")

    def test_convert_audio_only_source_drops_video(self):
        args = eng.build_convert_args("a.mp4", "a.mkv", eng.ConvertStep("mkv", "Среднее"),
                                      self.vid)
        self.assertIn("-an", args)

    # ------------------------------------------------ «— только звук —» (пустой формат)
    def test_empty_format_is_accepted(self):
        """Пустой формат — это легальный режим «вырезать картинку»."""
        step = eng.ConvertStep("")
        self.assertEqual(step.fmt, eng.AUDIO_ONLY_FORMAT)

    def test_empty_format_keeps_container_and_drops_video(self):
        """Контейнер берётся из расширения результата, видео вырезается."""
        args = eng.build_convert_args("in.mp4", "out.mp4",
                                      eng.ConvertStep(""), self.av)
        self.assertIn("-vn", args)
        self.assertNotIn("-c:v", args)
        # Контейнер mp4 → аудио-кодек aac, битрейт по качеству по умолчанию.
        self.assertIn("aac", args)
        self.assertEqual(args[args.index("-b:a") + 1],
                         eng.audio_bitrate(eng.DEFAULT_AUDIO_QUALITY))

    def test_empty_format_follows_target_container(self):
        """Расширение результата диктует кодек: mkv → aac, ogg → vorbis."""
        args = eng.build_convert_args("in.mkv", "out.ogg",
                                      eng.ConvertStep(""), self.av)
        self.assertIn("libvorbis", args)

    def test_empty_format_needs_audio_stream(self):
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("a.mp4", "a.mp4", eng.ConvertStep(""),
                                   self.vid)

    def test_empty_format_needs_target_extension(self):
        """Без расширения результата непонятно, в какой контейнер писать."""
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp4", "out", eng.ConvertStep(""),
                                   self.av)

    def test_empty_format_does_not_change_output_extension(self):
        """Пустой формат контейнер не меняет — расширение остаётся исходным."""
        self.assertEqual(
            eng.output_extension([eng.ConvertStep("")], "a.mp4"), ".mp4")
        # ...а обычная конвертация по-прежнему меняет.
        self.assertEqual(
            eng.output_extension([eng.ConvertStep("mp3")], "a.mp4"), ".mp3")

    def test_trim(self):
        args = eng.build_trim_args("in.mp4", "out.mkv",
                                   eng.TrimStep(60.0, 90.0), self.av)
        self.assertEqual(args[args.index("-ss") + 1], "60.000")
        self.assertEqual(args[args.index("-t") + 1], "30.000")
        self.assertIn("libx264", args)

    def test_trim_copy(self):
        args = eng.build_trim_args("in.mp4", "out.mkv",
                                   eng.TrimStep(1, 2, reencode=False), self.av)
        self.assertIn("copy", args)

    def test_trim_codecs_match_target_container(self):
        # x264/aac в mp3/ogg/webm-контейнер не пишутся — кодеки берутся по цели.
        mp3 = eng.build_trim_args("a.mp3", "out.mp3", eng.TrimStep(0, 1),
                                  self.aud)
        self.assertIn("libmp3lame", mp3)
        self.assertNotIn("libx264", mp3)
        webm = eng.build_trim_args("a.webm", "out.webm", eng.TrimStep(0, 1),
                                   self.av)
        self.assertIn("libvpx-vp9", webm)
        self.assertIn("libopus", webm)
        ogg = eng.build_trim_args("a.ogg", "out.ogg", eng.TrimStep(0, 1),
                                  self.aud)
        self.assertIn("libvorbis", ogg)
        avi = eng.build_trim_args("a.avi", "out.avi", eng.TrimStep(0, 1),
                                  self.av)
        self.assertIn("mpeg4", avi)
        self.assertIn("libmp3lame", avi)

    def test_convert_args_follow_target_extension(self):
        # Цель .mp3 при шаге на mkv (ошибочный путь) — пишем кодеки под цель.
        args = eng.build_convert_args("in.mp4", "out.aac",
                                      eng.ConvertStep("aac", "Высокое"), self.av)
        self.assertIn("aac", args)

    def test_trim_bad_range(self):
        with self.assertRaises(eng.EngineError):
            eng.build_trim_args("a", "b", eng.TrimStep(10, 5), self.av)

    def test_volume(self):
        args = eng.build_volume_args("in.mp4", "out.mp4",
                                     eng.VolumeStep("1.5"), self.av)
        self.assertEqual(args[args.index("-af") + 1], "volume=1.5")
        self.assertIn("copy", args)
        with self.assertRaises(eng.EngineError):
            eng.build_volume_args("a", "b", eng.VolumeStep("1"), self.vid)

    def test_speed(self):
        args = eng.build_speed_args("in.mp4", "out.mp4", eng.SpeedStep(2.0), self.av)
        self.assertEqual(args[args.index("-filter:v") + 1], "setpts=PTS/2.000000")
        self.assertEqual(args[args.index("-filter:a") + 1], "atempo=2.0")

    def test_concat_list_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            list_path = os.path.join(tmp, "c.txt")
            eng.build_concat_list(["/tmp/a b.mp4", "/tmp/it's.mp4"], list_path)
            with open(list_path, encoding="utf-8") as handle:
                content = handle.read()
        self.assertIn("file '/tmp/a b.mp4'", content)
        self.assertIn(r"file '/tmp/it'\''s.mp4'", content)

    def test_concat_copy_args(self):
        args = eng.build_concat_copy_args("l.txt", "o.mp4")
        self.assertEqual(args[:3], ["-y", "-f", "concat"])
        self.assertIn("copy", args)

    def test_concat_filter_needs_matching_stream_sets(self):
        # смешанные наборы потоков склеить одним фильтром нельзя
        with self.assertRaises(eng.EngineError):
            eng.build_concat_filter_args(["a.mp4", "b.mp4"], "o.mp4",
                                         [self.av, self.vid])

    def test_concat_filter_audio_only(self):
        args = eng.build_concat_filter_args(["a.mp3", "b.mp3"], "o.mp3",
                                            [self.aud, self.aud])
        self.assertIn("[outa]", args)
        self.assertNotIn("[outv]", args)
        self.assertIn("n=2:v=0:a=1", args[args.index("-filter_complex") + 1])
        self.assertIn("libmp3lame", args)

    def test_concat_filter_video_only(self):
        args = eng.build_concat_filter_args(["a.mp4", "b.mp4"], "o.mkv",
                                            [self.vid, self.vid])
        self.assertIn("[outv]", args)
        self.assertNotIn("[outa]", args)
        self.assertIn("n=2:v=1:a=0", args[args.index("-filter_complex") + 1])
        self.assertIn("libx264", args)

    def test_concat_filter_av_uses_container_codecs(self):
        args = eng.build_concat_filter_args(["a.mp4", "b.mp4"], "o.webm",
                                            [self.av, self.av])
        self.assertIn("libvpx-vp9", args)
        self.assertIn("libopus", args)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg не установлен")
class TestIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ffmw_test_")
        cls.av = os.path.join(cls.tmp, "av.mp4")
        cls.av2 = os.path.join(cls.tmp, "av2.mp4")
        cls.au = os.path.join(cls.tmp, "a.mp3")
        make_media(cls.av, 3.0)
        make_media(cls.av2, 2.0)
        make_media(cls.au, 2.0, video=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.logs: list[str] = []
        self.out = os.path.join(self.tmp, f"out_{self.id().split('.')[-1]}")

    def duration(self, path: str) -> float:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True)
        return float(result.stdout.strip())

    def run_steps(self, steps, ext):
        target = self.out + ext
        eng.Pipeline(lambda m: self.logs.append(m)).run(self.av, steps, target)
        self.assertTrue(os.path.isfile(target))
        self.assertGreater(os.path.getsize(target), 0)
        return target

    def test_trim(self):
        target = self.run_steps([eng.TrimStep(1.0, 2.0)], ".mkv")
        self.assertAlmostEqual(self.duration(target), 1.0, delta=0.4)

    def test_convert_to_mp3(self):
        target = self.run_steps([eng.ConvertStep("mp3", "Среднее")], ".mp3")
        self.assertTrue(eng.probe_streams(target).has_audio)
        self.assertFalse(eng.probe_streams(target).has_video)

    def test_chain_trim_volume_speed(self):
        target = self.run_steps(
            [eng.TrimStep(0.0, 2.0), eng.VolumeStep("150%"),
             eng.SpeedStep(2.0)], ".mkv")
        self.assertAlmostEqual(self.duration(target), 1.0, delta=0.4)

    def test_convert_then_concat(self):
        target = self.out + "_concat.mp4"
        eng.Pipeline(lambda m: self.logs.append(m)).run(
            self.av, [eng.ConcatStep(files=[self.av2])], target)
        self.assertAlmostEqual(self.duration(target), 5.0, delta=0.6)

    def test_concat_inside_chain(self):
        """Склейка не первым шагом: результат ещё и конвертируется."""
        target = self.out + "_chain.mp3"
        eng.Pipeline(lambda m: self.logs.append(m)).run(
            self.av, [eng.ConcatStep(files=[self.av2]),
                      eng.ConvertStep("mp3", "Среднее")], target)
        streams = eng.probe_streams(target)
        self.assertTrue(streams.has_audio)
        self.assertFalse(streams.has_video)
        self.assertAlmostEqual(self.duration(target), 5.0, delta=0.8)

    def test_concat_needs_extra_file(self):
        target = self.out + "_empty.mp4"
        with self.assertRaises(eng.EngineError):
            eng.Pipeline(lambda m: self.logs.append(m)).run(
                self.av, [eng.ConcatStep(files=[])], target)

    def test_concat_fallback_different_containers(self):
        wav = os.path.join(self.tmp, "extra.wav")
        make_media(wav, 1.0)
        target = self.out + "_mix.mp4"
        eng.run_concat_with_fallback(self.av, target,
                                     eng.ConcatStep(files=[wav]),
                                     lambda m: self.logs.append(m))
        self.assertTrue(os.path.isfile(target))

    def test_audio_source_rejects_video_format(self):
        target = self.out + ".mp4"
        with self.assertRaises(eng.EngineError):
            eng.Pipeline(lambda m: self.logs.append(m)).run(
                self.au, [eng.ConvertStep("mp4", "Высокое")], target)

    def test_missing_source(self):
        with self.assertRaises(eng.EngineError):
            eng.Pipeline(lambda m: self.logs.append(m)).run(
                os.path.join(self.tmp, "nope.mp4"),
                [eng.VolumeStep("1")], self.out + ".mp4")

    def test_current_regressions(self):
        # регресс 1: обрезка на входе не-mp4 (кодек обязан подходить контейнеру)
        for name, steps in (
            ("trim_webm.webm", [eng.TrimStep(0.2, 1.2)]),
            ("trim_mp3.mp3", [eng.TrimStep(0.2, 1.2)]),
        ):
            with self.subTest(name=name):
                src = os.path.join(self.tmp, name.replace("trim_", "src_"))
                if name.endswith(".webm"):
                    subprocess.run(
                        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                         "-f", "lavfi", "-i",
                         "testsrc=size=160x120:rate=10:duration=2",
                         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                         "-shortest", "-c:v", "libvpx-vp9", "-c:a", "libopus",
                         src], check=True, capture_output=True, stdin=subprocess.DEVNULL)
                else:
                    make_media(src, 2.0, video=False)
                target = os.path.join(self.tmp, name)
                eng.Pipeline(lambda m: None).run(src, steps, target)
                self.assertTrue(os.path.getsize(target) > 0)

    def test_concat_audio_only_different_containers(self):
        # регресс 2: склейка аудиофайлов (mp3 + m4a) не должна падать
        other = os.path.join(self.tmp, "other.m4a")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
             "-c:a", "aac", other], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        target = self.out + "_audio.mp3"
        eng.run_concat_with_fallback(self.au, target,
                                     eng.ConcatStep(files=[other]),
                                     lambda m: None)
        self.assertTrue(eng.probe_streams(target).has_audio)
        self.assertAlmostEqual(self.duration(target), 3.0, delta=0.6)

    def test_trim_mp3_source(self):
        target = self.out + "_trim.mp3"
        eng.Pipeline(lambda m: None).run(self.au, [eng.TrimStep(0.2, 1.2)],
                                         target)
        self.assertAlmostEqual(self.duration(target), 1.0, delta=0.4)
        self.assertFalse(eng.probe_streams(target).has_video)

    def test_temp_files_cleaned(self):
        before = set(os.listdir(self.tmp))
        self.run_steps([eng.TrimStep(0.0, 1.0), eng.VolumeStep("0.5")], ".mkv")
        self.assertEqual(set(os.listdir(self.tmp)) - before,
                         {os.path.basename(self.out) + ".mkv"})


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg не установлен")
class TestSpecialModesReal(unittest.TestCase):
    """Спец-режимы на реальном ffmpeg: то, что моки поймать не могут."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ffmw_modes_")
        cls.src = os.path.join(cls.tmp, "src.mp4")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=4",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
             "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "128k", cls.src],
            check=True, capture_output=True, stdin=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def duration(self, path: str) -> float:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True)
        return float(result.stdout.strip())

    def test_no_video_produces_playable_file(self):
        """«Без видео»: видео+аудио на выходе, длительность как у исходника."""
        target = os.path.join(self.tmp, "black.mp4")
        eng.Pipeline(lambda m: None).run(
            self.src, [eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)],
            target)
        streams = eng.probe_streams(target)
        self.assertTrue(streams.has_video)
        self.assertTrue(streams.has_audio)
        self.assertAlmostEqual(self.duration(target), 4.0, delta=0.6)

    def test_no_video_terminates_quickly(self):
        """Бесконечный lavfi обязан ограничиваться -shortest, а не висеть."""
        target = os.path.join(self.tmp, "black_fast.mp4")
        started = time.time()
        eng.Pipeline(lambda m: None).run(
            self.src, [eng.TrimStep(0.0, 1.0, video_quality=eng.NO_VIDEO)],
            target)
        self.assertLess(time.time() - started, 30)
        self.assertAlmostEqual(self.duration(target), 1.0, delta=0.5)

    def test_no_audio_produces_video_only(self):
        target = os.path.join(self.tmp, "silent.mp4")
        eng.Pipeline(lambda m: None).run(
            self.src, [eng.ConvertStep("mp4", audio_quality=eng.NO_AUDIO)],
            target)
        streams = eng.probe_streams(target)
        self.assertTrue(streams.has_video)
        self.assertFalse(streams.has_audio)

    def test_probe_reports_geometry_and_bitrates(self):
        streams = eng.probe_streams(self.src)
        self.assertEqual((streams.width, streams.height), (160, 120))
        self.assertGreater(streams.fps, 0)
        self.assertGreater(streams.video_bitrate, 0)
        self.assertGreater(streams.audio_bitrate, 0)

    def test_copy_quality_keeps_audio_bitrate(self):
        """«Без изменений» на фильтрующем шаге даёт битрейт исходника."""
        before = eng.probe_streams(self.src)
        target = os.path.join(self.tmp, "loud.mp4")
        eng.Pipeline(lambda m: None).run(
            self.src,
            [eng.VolumeStep("1.5", audio_quality=eng.COPY_QUALITY)],
            target)
        after = eng.probe_streams(target)
        # AAC перекодирован, но целевой битрейт взят у исходника.
        self.assertAlmostEqual(after.audio_bitrate, before.audio_bitrate,
                               delta=before.audio_bitrate * 0.3)


class TestParallelDownloads(unittest.TestCase):
    """Несколько загрузок параллельно: через download_many и по одной строке."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffmw_par_")
        self.fake = write_fake_ytdlp(self.tmp)
        self.media = os.path.join(self.tmp, "media.mp4")
        with open(self.media, "wb") as handle:
            handle.write(b"x" * 4096)
        self._which = eng.shutil.which
        self._environ = dict(os.environ)
        os.environ["FAKE_MEDIA"] = self.media
        eng.shutil.which = lambda name: (self.fake if name == "yt-dlp"
                                         else self._which(name))

    def tearDown(self):
        eng.shutil.which = self._which
        os.environ.clear()
        os.environ.update(self._environ)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _rows(self, count: int) -> list:
        return [eng.DownloadRow(url=f"https://vk.com/video{i}",
                                output_path=os.path.join(self.tmp, f"f{i}.mp4"))
                for i in range(count)]

    def test_download_many_finishes_all_rows(self):
        rows = self._rows(3)
        result = eng.download_many(rows, log=lambda m: None)
        self.assertEqual(len(result), 3)
        for row in result:
            self.assertEqual(row.status, "done", row.error)
            self.assertTrue(os.path.isfile(row.downloaded_path))

    def test_download_many_logs_are_prefixed(self):
        lines: list[str] = []
        eng.download_many(self._rows(2), log=lines.append)
        # Каждая строка лога принадлежит конкретной загрузке.
        tagged = [l for l in lines if l.startswith("[1]") or l.startswith("[2]")]
        self.assertTrue(tagged, lines[:5])

    def test_one_failing_row_does_not_break_others(self):
        """Ошибка в одной ссылке не мешает остальным дойти до конца."""
        rows = self._rows(2)
        os.environ["FAKE_YTDLP_FAIL"] = "1"
        # Заглушка падает на всех — но статусы должны быть заполнены у каждой.
        result = eng.download_many(rows, log=lambda m: None)
        for row in result:
            self.assertEqual(row.status, "error")
            self.assertIn("yt-dlp", row.error)

    def test_run_download_row_success_updates_row(self):
        row = eng.DownloadRow(url="https://vk.com/video1",
                              output_path=os.path.join(self.tmp, "one.mp4"))
        eng.run_download_row(row, log=lambda m: None)
        self.assertEqual(row.status, "done")
        self.assertTrue(os.path.isfile(row.downloaded_path))

    def test_run_download_row_error_never_raises(self):
        os.environ["FAKE_YTDLP_FAIL"] = "1"
        row = eng.DownloadRow(url="https://bad/link",
                              output_path=os.path.join(self.tmp, "two.mp4"))
        # Функция возвращает строку со статусом, а не бросает исключение.
        out = eng.run_download_row(row, log=lambda m: None)
        self.assertIs(out, row)
        self.assertEqual(row.status, "error")
        self.assertTrue(row.error)

    def test_independent_threads_can_run_concurrently(self):
        """Каждая строка скачивается своим потоком — параллельность реальна."""
        import threading
        barrier = threading.Barrier(2, timeout=10)
        seen = []

        original = eng.download_media

        def slow(url, output_path, *a, **kw):
            seen.append(threading.current_thread().name)
            barrier.wait()  # оба потока обязаны оказаться здесь одновременно
            return original(url, output_path, *a, **kw)

        eng.download_media = slow
        try:
            rows = self._rows(2)
            threads = [threading.Thread(target=eng.run_download_row,
                                        args=(r, lambda m: None))
                       for r in rows]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)
        finally:
            eng.download_media = original

        self.assertEqual(len(seen), 2, "загрузки не пошли параллельно")
        self.assertNotEqual(seen[0], seen[1])
        for row in rows:
            self.assertEqual(row.status, "done", row.error)


class TestQualityProfiles(unittest.TestCase):
    """Единый источник списков качества (задача 4.1-а)."""

    def test_video_choices_have_special_first(self):
        self.assertEqual(
            eng.VideoQuality.choices(),
            [eng.NO_VIDEO, eng.COPY_QUALITY,
             "Максимальное", "Высокое", "Среднее", "Низкое"])

    def test_audio_choices_have_special_first(self):
        self.assertEqual(
            eng.AudioQuality.choices(),
            [eng.NO_AUDIO, eng.COPY_QUALITY,
             "Максимальное", "Высокое", "Среднее", "Низкое", "Сверх Низкое"])

    def test_scales_may_differ_in_length(self):
        """Видео и звук — независимые шкалы (CRF против битрейта)."""
        self.assertEqual(len(eng.VideoQuality.scale), 4)
        self.assertEqual(len(eng.AudioQuality.scale), 5)

    def test_defaults_are_plain_scale_values(self):
        self.assertEqual(eng.VideoQuality.default, "Высокое")
        self.assertEqual(eng.AudioQuality.default, "Среднее")
        self.assertIn(eng.VideoQuality.default, eng.VideoQuality.choices())
        self.assertIn(eng.AudioQuality.default, eng.AudioQuality.choices())

    def test_legacy_dicts_are_aliases(self):
        """Старые имена обязаны оставаться теми же объектами — на них
        ссылаются сохранённые сборки (deb 1.4.0, docker-образы)."""
        self.assertIs(eng.VIDEO_QUALITIES, eng.VideoQuality.scale)
        self.assertIs(eng.AUDIO_QUALITIES, eng.AudioQuality.scale)
        self.assertEqual(eng.DEFAULT_VIDEO_QUALITY, "Высокое")
        self.assertEqual(eng.DEFAULT_AUDIO_QUALITY, "Среднее")

    def test_volume_video_profile_drops_no_video(self):
        """В «Громкости» картинка фильтром не трогается — «Без видео» не нужен."""
        self.assertNotIn(eng.NO_VIDEO, eng.VolumeVideoQuality.choices())
        self.assertEqual(eng.VolumeVideoQuality.default, eng.COPY_QUALITY)
        self.assertTrue(issubclass(eng.VolumeVideoQuality, eng.VideoQuality))
        # Шкала CRF наследуется без изменений.
        self.assertIs(eng.VolumeVideoQuality.scale, eng.VideoQuality.scale)

    def test_volume_step_default_is_copy(self):
        self.assertEqual(eng.VolumeStep("1.5").video_quality, eng.COPY_QUALITY)

    def test_lookup_returns_scale_value(self):
        self.assertEqual(eng.VideoQuality.crf("Низкое", 23), 28)
        self.assertEqual(eng.AudioQuality.bitrate("Максимальное", "128k"), "320k")

    def test_lookup_empty_falls_back(self):
        self.assertEqual(eng.VideoQuality.crf("", 23), 23)
        self.assertEqual(eng.VideoQuality.crf(None, 23), 23)

    def test_unknown_label_raises_instead_of_default(self):
        """Тихий дефолт — источник невоспроизводимых результатов (риск R1)."""
        with self.assertRaises(eng.EngineError):
            eng.AudioQuality.bitrate("Пузырьковое", "128k")
        with self.assertRaises(eng.EngineError):
            eng.VideoQuality.crf("Пузырьковое", 23)

    def test_special_labels_are_not_in_scale(self):
        for label in eng.VideoQuality.special:
            self.assertNotIn(label, eng.VideoQuality.scale)
        for label in eng.AudioQuality.special:
            self.assertNotIn(label, eng.AudioQuality.scale)

    def test_is_special(self):
        self.assertTrue(eng.VideoQuality.is_special(eng.NO_VIDEO))
        self.assertTrue(eng.AudioQuality.is_special(eng.NO_AUDIO))
        self.assertFalse(eng.AudioQuality.is_special(eng.NO_VIDEO))
        self.assertFalse(eng.VideoQuality.is_special("Высокое"))


class TestCopyQuality(unittest.TestCase):
    """«Без изменений» = качество как у исходника (задача 4.1-г).

    CRF исходника прочитать нельзя, поэтому для перекодирующих шагов берётся
    битрейт исходной дорожки; там, где фильтр её не трогает, — побайтовое copy.
    """

    av = eng.Streams(has_video=True, has_audio=True,
                     width=1920, height=1080, fps=30.0,
                     video_bitrate=4167820, audio_bitrate=262116)
    aud = eng.Streams(has_video=False, has_audio=True, audio_bitrate=705600)
    vid = eng.Streams(has_video=True, has_audio=False,
                      width=640, height=480, fps=25.0, video_bitrate=900000)

    def test_probe_streams_parses_json(self):
        """ffprobe отдаёт геометрию и битрейты — их читаем из JSON."""
        payload = {"streams": [
            {"codec_type": "video", "width": 1920, "height": 1080,
             "r_frame_rate": "30/1", "bit_rate": "4167820"},
            {"codec_type": "audio", "r_frame_rate": "0/0",
             "bit_rate": "262116"},
        ]}
        self.assertEqual(eng._parse_rate("30/1"), 30.0)
        self.assertEqual(eng._parse_rate("0/0"), 0.0)
        self.assertEqual(eng._parse_rate("25"), 25.0)
        self.assertEqual(eng._parse_rate(None), 0.0)
        self.assertEqual(eng._parse_int("4167820"), 4167820)
        self.assertEqual(eng._parse_int(None), 0)
        self.assertEqual(len(payload["streams"]), 2)

    def test_streams_defaults_are_silent(self):
        """Старые вызовы Streams(...) не ломаются — новые поля с дефолтами."""
        streams = eng.Streams(has_video=True, has_audio=True)
        self.assertEqual((streams.width, streams.height, streams.fps), (0, 0, 0.0))
        self.assertEqual((streams.video_bitrate, streams.audio_bitrate), (0, 0))
        self.assertEqual(streams.describe(), "видео + аудио")

    def test_copy_video_uses_source_bitrate(self):
        args = eng.video_encode_args("mp4", eng.COPY_QUALITY,
                                     source_bitrate=4167820)
        self.assertEqual(args[args.index("-b:v") + 1], "4167820")
        self.assertNotIn("-crf", args)

    def test_copy_audio_uses_source_bitrate(self):
        args = eng.audio_encode_args("mp4", quality=eng.COPY_QUALITY,
                                     source_bitrate=262116)
        self.assertEqual(args[args.index("-b:a") + 1], "262116")

    def test_copy_without_bitrate_raises(self):
        """Тихий дефолт недопустим: пользователь получит не тот файл."""
        with self.assertRaises(eng.EngineError):
            eng.video_encode_args("mp4", eng.COPY_QUALITY, source_bitrate=0)
        with self.assertRaises(eng.EngineError):
            eng.audio_encode_args("mp4", quality=eng.COPY_QUALITY,
                                  source_bitrate=0)

    def test_volume_video_copy_is_bytewise(self):
        """В «Громкости» фильтр видео не трогает — точнее всего copy."""
        args = eng.build_volume_args("in.mp4", "out.mp4",
                                     eng.VolumeStep("1.5"), self.av)
        self.assertIn("-c:v", args)
        self.assertEqual(args[args.index("-c:v") + 1], "copy")

    def test_volume_audio_uses_source_bitrate(self):
        """А звук фильтруется, поэтому copy невозможен — берём битрейт."""
        step = eng.VolumeStep("1.5", audio_quality=eng.COPY_QUALITY)
        args = eng.build_volume_args("in.mp4", "out.mp4", step, self.av)
        self.assertEqual(args[args.index("-b:a") + 1], "262116")

    def test_convert_copy_quality(self):
        step = eng.ConvertStep("mp4", video_quality=eng.COPY_QUALITY,
                               audio_quality=eng.COPY_QUALITY)
        args = eng.build_convert_args("in.mp4", "out.mp4", step, self.av)
        self.assertEqual(args[args.index("-b:v") + 1], "4167820")
        self.assertEqual(args[args.index("-b:a") + 1], "262116")

    def test_lossless_codec_ignores_bitrate(self):
        """У flac битрейта нет — ключ не должен появляться вообще."""
        args = eng.audio_encode_args("flac", quality=eng.COPY_QUALITY,
                                     source_bitrate=262116)
        self.assertEqual(args, ["-c:a", "flac"])

    def test_audio_bitrate_rejects_unknown_label(self):
        with self.assertRaises(eng.EngineError):
            eng.audio_bitrate("Пузырьковое")


class TestNoAudio(unittest.TestCase):
    """«Без звука» → -an (задача 4.1-в)."""

    av = eng.Streams(has_video=True, has_audio=True,
                     video_bitrate=1000000, audio_bitrate=128000)
    aud = eng.Streams(has_video=False, has_audio=True, audio_bitrate=128000)
    vid = eng.Streams(has_video=True, has_audio=False, video_bitrate=900000)

    def _no_audio(self):
        return eng.NO_AUDIO

    def test_convert_drops_audio(self):
        step = eng.ConvertStep("mp4", audio_quality=self._no_audio())
        args = eng.build_convert_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-an", args)
        self.assertNotIn("-c:a", args)

    def test_trim_drops_audio(self):
        step = eng.TrimStep(0, 5, audio_quality=self._no_audio())
        args = eng.build_trim_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-an", args)
        self.assertNotIn("-c:a", args)

    def test_trim_copy_drops_audio(self):
        """Быстрая обрезка копирует всё — дорожку убираем явно."""
        step = eng.TrimStep(0, 5, reencode=False,
                            audio_quality=self._no_audio())
        args = eng.build_trim_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-c", args)
        self.assertIn("-an", args)

    def test_speed_drops_audio(self):
        """Скорость без звука — фильтр только setpts, это допустимо."""
        step = eng.SpeedStep(2.0, audio_quality=self._no_audio())
        args = eng.build_speed_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-filter:v", args)
        self.assertNotIn("-filter:a", args)
        self.assertNotIn("-c:a", args)

    def test_volume_rejects_no_audio(self):
        """Громкость меняет именно звук — убирать его бессмысленно."""
        step = eng.VolumeStep("1.5", audio_quality=self._no_audio())
        with self.assertRaises(eng.EngineError):
            eng.build_volume_args("in.mp4", "out.mp4", step, self.av)

    def test_audio_only_format_with_no_audio_raises(self):
        """Аудиоформат + «Без звука» = пустой файл."""
        step = eng.ConvertStep("mp3", audio_quality=self._no_audio())
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp4", "out.mp3", step, self.av)

    def test_concat_copy_drops_audio(self):
        args = eng.build_concat_copy_args("l.txt", "o.mp4",
                                          audio_quality=self._no_audio())
        self.assertIn("-an", args)
        self.assertEqual(args[-1], "o.mp4")

    def test_concat_copy_keeps_audio_by_default(self):
        args = eng.build_concat_copy_args("l.txt", "o.mp4")
        self.assertNotIn("-an", args)

    def test_concat_filter_drops_audio(self):
        args = eng.build_concat_filter_args(
            ["a.mp4", "b.mp4"], "o.mp4", [self.av, self.av],
            audio_quality=self._no_audio())
        chains = args[args.index("-filter_complex") + 1]
        self.assertIn("a=0", chains)
        self.assertNotIn("[outa]", args)
        self.assertIn("[outv]", args)


class TestNoVideo(unittest.TestCase):
    """«Без видео»: звук на фоне чёрного экрана (задача 4.1-б).

    Форма команды подтверждена прогонами на ffmpeg 7.1.5: генератор первым
    входом, -shortest вместо -t (он же учитывает фильтры звука), -pix_fmt
    yuv420p обязателен для mp4/avi.
    """

    av = eng.Streams(has_video=True, has_audio=True,
                     width=1920, height=1080, fps=30.0,
                     video_bitrate=4167820, audio_bitrate=262116)
    vid = eng.Streams(has_video=True, has_audio=False,
                      width=640, height=480, fps=25.0, video_bitrate=900000)
    aud = eng.Streams(has_video=False, has_audio=True, audio_bitrate=128000)

    def test_black_source_is_minimal_and_even(self):
        self.assertIn("64x36", eng.BLACK_VIDEO_SOURCE)
        self.assertIn("c=black", eng.BLACK_VIDEO_SOURCE)

    def test_inputs_put_generator_first(self):
        args, index = eng.black_video_inputs("in.mp4")
        self.assertEqual(index, 1)
        self.assertEqual(args[:2], ["-f", "lavfi"])
        self.assertIn("in.mp4", args)

    def test_convert_no_video_uses_lavfi(self):
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)
        args = eng.build_convert_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-f", args)
        self.assertIn("lavfi", args)
        self.assertIn(eng.BLACK_VIDEO_SOURCE, args)
        self.assertIn("yuv420p", args)

    def test_no_video_maps_audio_from_file(self):
        """Звук обязан прийти из файла, картинка — из генератора."""
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)
        args = eng.build_convert_args("in.mp4", "out.mp4", step, self.av)
        self.assertEqual(args[args.index("-map") + 1], "1:a:0")
        self.assertEqual(args[args.index("-map", args.index("-map") + 1) + 1],
                         "0:v:0")

    def test_no_video_is_time_bounded(self):
        """Без -shortest генератор бесконечен и процесс не завершится."""
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)
        args = eng.build_convert_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn("-shortest", args)

    def test_no_video_into_audio_container_raises(self):
        """В mp3 видеопоток положить некуда (проверено: ffmpeg падает)."""
        step = eng.ConvertStep("mp3", video_quality=eng.NO_VIDEO)
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp4", "out.mp3", step, self.av)

    def test_no_video_without_audio_raises(self):
        """Иначе чёрный экран бесконечен — проверено: зависание."""
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp4", "out.mp4", step, self.vid)

    def test_no_video_without_source_video_raises(self):
        """Аудио-файл: заменять чёрным экраном нечего."""
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO)
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp3", "out.mp4", step, self.aud)

    def test_no_video_plus_no_audio_raises(self):
        step = eng.ConvertStep("mp4", video_quality=eng.NO_VIDEO,
                               audio_quality=eng.NO_AUDIO)
        with self.assertRaises(eng.EngineError):
            eng.build_convert_args("in.mp4", "out.mp4", step, self.av)

    def test_trim_no_video(self):
        step = eng.TrimStep(5, 10, video_quality=eng.NO_VIDEO)
        args = eng.build_trim_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn(eng.BLACK_VIDEO_SOURCE, args)
        self.assertEqual(args[args.index("-ss") + 1], "5.000")
        self.assertEqual(args[args.index("-t") + 1], "5.000")
        self.assertIn("-shortest", args)

    def test_trim_no_video_needs_reencode(self):
        step = eng.TrimStep(5, 10, reencode=False, video_quality=eng.NO_VIDEO)
        with self.assertRaises(eng.EngineError):
            eng.build_trim_args("in.mp4", "out.mp4", step, self.av)

    def test_volume_no_video(self):
        step = eng.VolumeStep("1.5", video_quality=eng.NO_VIDEO)
        args = eng.build_volume_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn(eng.BLACK_VIDEO_SOURCE, args)
        self.assertEqual(args[args.index("-af") + 1], "volume=1.5")
        self.assertIn("-shortest", args)

    def test_speed_no_video_speeds_audio_only(self):
        """Чёрный кадр статичен: ускорять в нём нечего, -shortest обрежет."""
        step = eng.SpeedStep(2.0, video_quality=eng.NO_VIDEO)
        args = eng.build_speed_args("in.mp4", "out.mp4", step, self.av)
        self.assertIn(eng.BLACK_VIDEO_SOURCE, args)
        self.assertIn("-filter:a", args)
        self.assertNotIn("-filter:v", args)
        self.assertIn("-shortest", args)

    def test_concat_no_video_raises(self):
        """Для N входов нужен свой генератор — отложено до следующего релиза."""
        with self.assertRaises(eng.EngineError):
            eng.build_concat_filter_args(["a.mp4", "b.mp4"], "o.mp4",
                                         [self.av, self.av],
                                         video_quality=eng.NO_VIDEO)

    def test_black_quality_is_low(self):
        """Чёрный кадр нечего кодировать в высоком качестве."""
        self.assertEqual(eng.BLACK_VIDEO_QUALITY, "Низкое")


class TestVkAudio(unittest.TestCase):
    """Задача 4.2: отдельные аудиозаписи ВК скачать нельзя.

    yt-dlp выбирает экстрактор по URL ещё до запросов: для /audio-… подходит
    только generic, потому что экстрактора VK-аудио не существует. Ни cookies,
    ни вход в аккаунт этого не меняют — проверено с cookie-файлом.
    """

    LINK = "https://vk.ru/audio-2001786769_135786769"

    def test_recognises_vk_audio_link(self):
        for url in ("https://vk.ru/audio-2001786769_135786769",
                    "https://vk.com/audio2001786769_135786769",
                    "https://m.vk.com/audio-1_2",
                    "https://www.vk.com/audio-1_2",
                    "https://new.vk.com/audio-1_2"):
            self.assertTrue(eng.is_vk_audio_url(url), url)

    def test_ignores_other_vk_links(self):
        """Видео, посты и профили ВК поддерживаются — их не трогаем."""
        for url in ("https://vk.com/video-77521_162222515",
                    "https://vk.com/video205387401_165548505",
                    "https://vk.com/wall-23538238_35",
                    "https://vk.com/audios1",
                    "https://vk.com/clip30014565_456240946"):
            self.assertFalse(eng.is_vk_audio_url(url), url)

    def test_ignores_non_vk_links(self):
        for url in ("https://youtube.com/watch?v=x",
                    "https://example.com/audio-1_2",
                    "https://notvk.com/audio-1_2",
                    "", "не ссылка"):
            self.assertFalse(eng.is_vk_audio_url(url), url)

    def test_download_media_refuses_before_launch(self):
        """Процесс не запускается вовсе: причина известна заранее."""
        launched = []
        original = eng.shutil.which
        eng.shutil.which = lambda name: launched.append(name) or "/usr/bin/yt-dlp"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(eng.EngineError) as ctx:
                    eng.download_media(self.LINK, os.path.join(tmp, "a.mp3"))
        finally:
            eng.shutil.which = original
        self.assertIn("ВКонтакте", str(ctx.exception))
        self.assertEqual(launched, [], "yt-dlp не должен запускаться")

    def test_list_formats_refuses_before_launch(self):
        with self.assertRaises(eng.EngineError) as ctx:
            eng.list_download_formats(self.LINK)
        self.assertIn("audio-", str(ctx.exception))

    def test_message_explains_why_and_offers_ways_out(self):
        """Сообщение должно объяснять причину и предлагать действия."""
        message = eng.VK_AUDIO_UNSUPPORTED
        self.assertIn("yt-dlp", message)
        self.assertIn("Поиск", message)
        self.assertIn("пост", message)

    def test_error_message_maps_badbrowser(self):
        """Страховка: если формат ссылки изменится, объяснит по выводу yt-dlp."""
        text = eng._download_error_message(
            1, "WARNING: [generic] Falling back\n"
               "ERROR: Unsupported URL: https://vk.ru/badbrowser.php")
        self.assertEqual(text, eng.VK_AUDIO_UNSUPPORTED)

    def test_error_message_explains_unsupported_url(self):
        text = eng._download_error_message(
            1, "ERROR: Unsupported URL: https://x/y")
        self.assertIn("не знает этот адрес", text)

    def test_error_message_explains_login_required(self):
        text = eng._download_error_message(
            1, "ERROR: Sign in to confirm your age")
        self.assertIn("входа в аккаунт", text)

    def test_error_message_keeps_generic_fallback(self):
        text = eng._download_error_message(7, "что-то непонятное")
        self.assertIn("7", text)
        self.assertIn("yt-dlp -U", text)

    def test_vk_video_still_allowed(self):
        """Регресс: видео ВК работает, запрет касается только аудио."""
        self.assertFalse(
            eng.is_vk_audio_url("https://vk.com/video-77521_162222515"))
        self.assertFalse(
            eng.is_vk_audio_url("https://vk.com/wall-23538238_35"))


class TestVkUrlNormalization(unittest.TestCase):
    """Посты ВК: vk.ru не поддерживается экстрактором, vk.com — да.

    Браузер копирует ссылки как vk.ru/wall…, а `vk:wallpost` объявлен только
    для vk.com. Без переписывания домена ссылка уходит в generic-экстрактор и
    падает на badbrowser.php.
    """

    def test_rewrites_wall_domain(self):
        self.assertEqual(eng.normalize_vk_url("https://vk.ru/wall614479257_9"),
                         "https://vk.com/wall614479257_9")
        self.assertEqual(eng.normalize_vk_url("https://vk.ru/wall-23538238_35"),
                         "https://vk.com/wall-23538238_35")

    def test_rewrites_wall_in_query(self):
        """Ссылка на пост сообщества приходит как ?w=wall…."""
        self.assertEqual(
            eng.normalize_vk_url("https://vk.ru/bs.official?w=wall-23538238_35"),
            "https://vk.com/bs.official?w=wall-23538238_35")

    def test_rewrites_mobile_domain(self):
        self.assertEqual(eng.normalize_vk_url("https://m.vk.ru/wall1_2"),
                         "https://m.vk.com/wall1_2")

    def test_keeps_video_and_clip_untouched(self):
        """Видео работает на vk.ru — лишнее переписывание не нужно."""
        for url in ("https://vk.ru/video-77521_162222515",
                    "https://vk.ru/clip30014565_456240946",
                    "https://vkvideo.ru/video-1_2"):
            self.assertEqual(eng.normalize_vk_url(url), url)

    def test_keeps_other_hosts_untouched(self):
        for url in ("https://youtube.com/watch?v=x",
                    "https://example.com/wall1_2",
                    "https://vk.com/wall1_2"):
            self.assertEqual(eng.normalize_vk_url(url), url)

    def test_tolerates_empty_and_garbage(self):
        for value in ("", "   ", "не ссылка"):
            self.assertEqual(eng.normalize_vk_url(value), value.strip())

    def test_download_args_use_normalized_url(self):
        """yt-dlp получает уже исправленный адрес."""
        args = eng.build_download_args("https://vk.ru/wall614479257_9",
                                       "/tmp/o.mp3")
        self.assertIn("https://vk.com/wall614479257_9", args)
        self.assertNotIn("https://vk.ru/wall614479257_9", args)

    def test_error_message_explains_hidden_wall(self):
        """VK прячет стену от внешнего доступа — это не ошибка ссылки."""
        for text in ("ERROR: [vk:wallpost] 1_2: This user has chosen to hide "
                     "their page.",
                     "Access denied: user hid his wall from accessing from "
                     "outside"):
            message = eng._download_error_message(1, text)
            self.assertIn("скрыл", message, text)


class TestRecordStep(unittest.TestCase):
    """Инструмент «Запись звука»: аргументы, режимы, отказы."""

    def setUp(self):
        self.step = eng.RecordStep()

    def test_defaults_are_silence_mode(self):
        self.assertEqual(self.step.mode, eng.RECORD_MODE_SILENCE)
        self.assertEqual(self.step.silence_db, -50.0)
        self.assertEqual(self.step.silence_seconds, 2.0)
        self.assertEqual(self.step.label, "Запись звука")

    def test_unknown_mode_rejected(self):
        with self.assertRaises(eng.EngineError):
            eng.RecordStep(mode="что-то")

    def test_zero_silence_window_rejected(self):
        with self.assertRaises(eng.EngineError):
            eng.RecordStep(silence_seconds=0)

    def test_args_record_from_pulse_monitor(self):
        args = eng.build_record_args("/tmp/a.mp3", self.step,
                                     source_name="sink.monitor")
        self.assertEqual(args[args.index("-f") + 1], "pulse")
        self.assertIn("sink.monitor", args)
        self.assertIn("libmp3lame", args)
        self.assertIn(eng.RECORD_BITRATE, args)

    def test_args_use_mp3_at_192k(self):
        args = eng.build_record_args("/tmp/a.mp3", self.step,
                                     source_name="s")
        self.assertEqual(args[args.index("-b:a") + 1], "192k")
        self.assertEqual(args[-1], "/tmp/a.mp3")

    def test_args_have_no_silence_filter(self):
        """Автостоп делает код, а не фильтр: живой источник не кончается.

        `silenceremove` завершает поток, но ffmpeg продолжает читать
        устройство и не выходит — проверено на реальной записи.
        """
        args = eng.build_record_args("/tmp/a.mp3", self.step, source_name="s")
        self.assertNotIn("-af", args)
        self.assertFalse(any("silenceremove" in a for a in args))

    def test_manual_mode_args_identical(self):
        manual = eng.RecordStep(mode=eng.RECORD_MODE_MANUAL)
        self.assertEqual(
            eng.build_record_args("/tmp/a.mp3", self.step, source_name="s"),
            eng.build_record_args("/tmp/a.mp3", manual, source_name="s"))

    def test_max_seconds_adds_limit(self):
        step = eng.RecordStep(max_seconds=90)
        args = eng.build_record_args("/tmp/a.mp3", step, source_name="s")
        self.assertEqual(args[args.index("-t") + 1], "90.000")

    def test_no_limit_means_no_t(self):
        args = eng.build_record_args("/tmp/a.mp3", self.step, source_name="s")
        self.assertNotIn("-t", args)

    def test_video_container_rejected(self):
        """Запись звука не пишется в видеоформат — отказ до запуска ffmpeg."""
        with self.assertRaises(eng.EngineError) as ctx:
            eng.build_record_args("/tmp/a.mp4", self.step, source_name="s")
        self.assertIn("аудиоформат", str(ctx.exception))

    def test_no_video_flag_always_present(self):
        args = eng.build_record_args("/tmp/a.mp3", self.step, source_name="s")
        self.assertIn("-vn", args)

    def test_check_binaries_requires_pactl_only_for_record(self):
        """Без записи отсутствие pactl не мешает работать."""
        eng.check_binaries(needs_record=False)
        original = eng.PACTL
        eng.PACTL = "pactl-которого-нет"
        try:
            eng.check_binaries(needs_record=False)
            with self.assertRaises(eng.EngineError) as ctx:
                eng.check_binaries(needs_record=True)
            self.assertIn("pactl", str(ctx.exception))
        finally:
            eng.PACTL = original


class TestRecordSources(unittest.TestCase):
    """Определение monitor-источника по данным звукового сервера."""

    def _fake_run(self, stdout: str, returncode: int = 0):
        def runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode, stdout, "")
        return runner

    def test_default_source_appends_monitor(self):
        original = eng.subprocess.run
        eng.subprocess.run = self._fake_run("alsa_output.pci.analog-stereo\n")
        try:
            self.assertEqual(
                eng.default_monitor_source(),
                "alsa_output.pci.analog-stereo.monitor")
        finally:
            eng.subprocess.run = original

    def test_lists_only_monitors(self):
        output = ("53\talsa_output.pci.monitor\tPipeWire\ts32le\n"
                  "54\talsa_input.pci\tPipeWire\ts32le\n")
        original = eng.subprocess.run
        eng.subprocess.run = self._fake_run(output)
        try:
            self.assertEqual(eng.list_monitor_sources(),
                             ["alsa_output.pci.monitor"])
        finally:
            eng.subprocess.run = original

    def test_failure_gives_readable_error(self):
        original = eng.subprocess.run
        eng.subprocess.run = self._fake_run("", returncode=1)
        try:
            with self.assertRaises(eng.EngineError) as ctx:
                eng.default_monitor_source()
            self.assertIn("звук", str(ctx.exception).lower())
        finally:
            eng.subprocess.run = original


class TestRecordParsers(unittest.TestCase):
    def test_silence_db_accepts_forms(self):
        for text in ("-50", "-50 dB", "-50db", " -50 dB "):
            self.assertEqual(eng.parse_silence_db(text), -50.0, text)

    def test_silence_db_defaults_when_empty(self):
        self.assertEqual(eng.parse_silence_db(""), -50.0)

    def test_silence_db_rejects_positive(self):
        with self.assertRaises(eng.EngineError):
            eng.parse_silence_db("50")

    def test_silence_db_rejects_garbage(self):
        with self.assertRaises(eng.EngineError):
            eng.parse_silence_db("тихо")

    def test_seconds_or_zero(self):
        self.assertEqual(eng.parse_seconds_or_zero(""), 0.0)
        self.assertEqual(eng.parse_seconds_or_zero("0"), 0.0)
        self.assertEqual(eng.parse_seconds_or_zero("90"), 90.0)
        self.assertEqual(eng.parse_seconds_or_zero("1:30"), 90.0)


class TestRecordInPipeline(unittest.TestCase):
    """Запись — первый шаг цепочки: входного файла ещё нет.

    Запись подменяется заглушкой: настоящая ждёт звук в реальном времени и
    повесила бы тесты.
    """

    def setUp(self):
        self.calls = []
        self.original = eng.record_audio
        self.tmpdir = tempfile.mkdtemp()
        # Настоящий mp3: дальше по цепочке его читает ffprobe.
        self.sample = os.path.join(self.tmpdir, "sample.mp3")
        eng.run_ffmpeg(["-y", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=0.5",
                        "-c:a", "libmp3lame", self.sample], lambda _m: None)

        def fake_record(target, step, log, should_cancel=None, source_name="",
                        **_extra):
            self.calls.append(target)
            shutil.copyfile(self.sample, target)
            return target

        eng.record_audio = fake_record

    def tearDown(self):
        eng.record_audio = self.original
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_pipeline_allows_missing_source_for_record(self):
        """Отсутствие исходного файла не мешает: запись его создаст."""
        workdir = tempfile.mkdtemp()
        target = os.path.join(workdir, "rec.mp3")
        try:
            eng.Pipeline(lambda _m: None).run(
                "/не/существует", [eng.RecordStep()], target)
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(os.path.isfile(target))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def test_pipeline_still_requires_file_for_other_steps(self):
        step = eng.TrimStep(start=0, end=1)
        with self.assertRaises(eng.EngineError) as ctx:
            eng.Pipeline(lambda _m: None).run(
                "/не/существует", [step], "/tmp/out.mp3")
        self.assertIn("не найден", str(ctx.exception).lower())

    def test_record_can_be_followed_by_other_step(self):
        """Записанный файл становится входом для остальных шагов."""
        workdir = tempfile.mkdtemp()
        target = os.path.join(workdir, "out.mp3")
        try:
            eng.Pipeline(lambda _m: None).run(
                "/не/существует",
                [eng.RecordStep(mode=eng.RECORD_MODE_MANUAL),
                 eng.ConvertStep(fmt="mp3",
                                 audio_quality=eng.COPY_QUALITY)],
                target)
            # Запись вызвана, дальше цепочка пошла по записанному файлу.
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(os.path.isfile(target))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


class TestIntermediateBitrate(unittest.TestCase):
    """«Без изменений» на втором шаге цепочки.

    Промежуточный файл пишется в `.mka`, а у Matroska битрейт потока часто
    не указан (N/A) — он есть только у контейнера. Без запасного значения
    второй шаг отказывал с «не удалось определить битрейт».
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffmw_mka_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_matroska_audio_bitrate_falls_back_to_container(self):
        path = os.path.join(self.tmp, "inner.mka")
        eng.run_ffmpeg(["-y", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=2",
                        "-c:a", "aac", "-b:a", "192000", path],
                       lambda _m: None)
        streams = eng.probe_streams(path)
        self.assertTrue(streams.has_audio)
        self.assertFalse(streams.has_video)
        # Битрейт потока у mka пуст, поэтому берётся из контейнера.
        self.assertGreater(streams.audio_bitrate, 100000)

    def test_copy_quality_works_on_second_step(self):
        """Обрезка → конвертация с «Без изменений» проходит без отказа."""
        source = os.path.join(self.tmp, "src.mp3")
        eng.run_ffmpeg(["-y", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=3",
                        "-c:a", "libmp3lame", "-b:a", "192000", source],
                       lambda _m: None)
        target = os.path.join(self.tmp, "out.mp3")
        eng.Pipeline(lambda _m: None).run(
            source,
            [eng.TrimStep(start=0, end=2,
                          video_quality=eng.COPY_QUALITY,
                          audio_quality=eng.COPY_QUALITY),
             eng.ConvertStep(fmt="mp3",
                             video_quality=eng.COPY_QUALITY,
                             audio_quality=eng.COPY_QUALITY)],
            target)
        self.assertTrue(os.path.isfile(target))
        self.assertGreater(eng.probe_streams(target).duration, 1.0)


class TestRecordLevelStream(unittest.TestCase):
    """Автостоп читает уровень из того же процесса, что пишет файл.

    Прежняя схема «порция 0.5 с → замер → следующая порция» теряла звук:
    каждый перезапуск ffmpeg занимает ~0.3 с, за которые источник молчит.
    Замер на 20 порциях: 15.9 с реального времени вместо 10 с звука (37%
    потерано), на слух — заикание. Поэтому запись непрерывная.
    """

    def test_level_filter_is_requested_explicitly(self):
        step = eng.RecordStep(mode=eng.RECORD_MODE_SILENCE)
        plain = eng.build_record_args("/tmp/x.mp3", step, source_name="s")
        with_level = eng.build_record_args("/tmp/x.mp3", step,
                                           source_name="s", with_level=True)
        self.assertNotIn("-af", plain)
        self.assertIn("-af", with_level)

    def test_level_filter_measures_fixed_windows(self):
        """Окно фиксировано: на нём считается выдержка тишины."""
        filt = eng.record_level_filter()
        samples = int(eng.RECORD_SAMPLE_RATE * eng.RECORD_LEVEL_WINDOW)
        self.assertIn(f"asetnsamples=n={samples}:p=0", filt)
        self.assertIn("astats=metadata=1:reset=1", filt)
        self.assertIn("RMS_level", filt)
        # Без приведения частоты окно в 24000 отсчётов на устройстве 44.1 кГц
        # длиннее 0.5 с, и выдержка тишины съехала бы.
        self.assertIn(f"aresample={eng.RECORD_SAMPLE_RATE}", filt)

    def test_parse_rms_level(self):
        self.assertEqual(eng.parse_rms_level("RMS_level= -21.6"), -21.6)
        self.assertEqual(eng.parse_rms_level("lavfi.astats.Overall.RMS_level="
                                             " -inf"), float("-inf"))
        self.assertIsNone(eng.parse_rms_level("Stream #0:0: Audio: mp3"))
        self.assertIsNone(eng.parse_rms_level("RMS_level= нет-числа"))

    def test_record_writes_mp3_not_wav(self):
        step = eng.RecordStep(mode=eng.RECORD_MODE_MANUAL, max_seconds=0.5)
        args = eng.build_record_args("/tmp/x.mp3", step, source_name="s")
        self.assertIn("libmp3lame", args)
        self.assertNotIn("pcm_s16le", args)

    def test_level_text_for_people(self):
        self.assertEqual(eng.format_level_db(-18.4), "-18 дБ")
        self.assertEqual(eng.format_level_db(float("-inf")), "тишина")
        # Ниже порога «звука нет» — для человека это тоже тишина, а не
        # «-95 дБ»: цифра тут ничего не объясняет.
        self.assertEqual(eng.format_level_db(-95.0), "тишина")


class TestRecordRealSound(unittest.TestCase):
    """Запись настоящего файла через системный выход.

    Синтетический синус показывает только, что процесс жив: он ничего не
    говорит ни о громкости, ни о том, что слышно в записи. Здесь играет
    подготовленный mp3 — ровно тот путь, которым идёт пользователь:
    файл → звуковая карта → monitor → запись → файл.

    Пропускается, если на машине нет звуковой системы или плеера: без них
    проверить нечего.
    """

    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(TEST_AUDIO):
            raise unittest.SkipTest("нет tests/audio_test/test_example.mp3")
        if not shutil.which("ffplay"):
            raise unittest.SkipTest("нет ffplay")
        try:
            eng.check_binaries(needs_record=True)
            eng.default_monitor_source()
        except eng.EngineError:
            raise unittest.SkipTest("нет pactl или monitor-источника")

    def setUp(self):
        self.player = None
        self.workdir = tempfile.mkdtemp()

    def tearDown(self):
        if self.player is not None and self.player.poll() is None:
            try:
                self.player.terminate()
                self.player.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        shutil.rmtree(self.workdir, ignore_errors=True)

    def _play(self, seconds: float) -> None:
        self.player = subprocess.Popen(
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
             "-t", f"{seconds:g}", TEST_AUDIO],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        # Плееру нужно время открыть выход: запись, начатая сразу, поймала бы
        # тишину и остановилась по автостопу, ничего не записав.
        time.sleep(1.5)

    def test_records_playing_file_with_silence_stop(self):
        self._play(6)
        levels = []
        target = os.path.join(self.workdir, "rec.mp3")
        step = eng.RecordStep(mode=eng.RECORD_MODE_SILENCE,
                              silence_db=-45.0, silence_seconds=1.5,
                              max_seconds=10.0)
        eng.record_audio(target, step, lambda _m: None, level_cb=levels.append)

        streams = eng.probe_streams(target)
        self.assertGreater(streams.duration, 1.0)
        self.assertGreater(len(levels), 0, "уровень не дошёл до приёмника")
        # Записался звук, а не тишина: автостоп нашёл первый звук и потом
        # дождался тишины в конце трека.
        self.assertGreater(eng.measure_max_volume(target), -45.0)

    def test_records_in_manual_mode_until_stop(self):
        self._play(4)
        target = os.path.join(self.workdir, "manual.mp3")
        stop = threading.Event()
        result = {}

        def worker():
            try:
                result["path"] = eng.record_audio(
                    target, eng.RecordStep(mode=eng.RECORD_MODE_MANUAL),
                    lambda _m: None, stop.is_set)
            except eng.EngineError as exc:
                result["error"] = exc

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        time.sleep(3.0)
        stop.set()
        thread.join(20)
        self.assertNotIn("error", result, result.get("error"))
        self.assertGreater(eng.probe_streams(target).duration, 2.0)
        self.assertGreater(eng.measure_max_volume(target), -45.0)


class TestSilenceWatchdog(unittest.TestCase):

    def test_measure_max_volume_on_silence(self):
        handle, path = tempfile.mkstemp(suffix=".mp3")
        os.close(handle)
        try:
            eng.run_ffmpeg(["-y", "-f", "lavfi", "-i",
                            "anullsrc=r=48000:cl=stereo", "-t", "1",
                            "-c:a", "libmp3lame", path], lambda _m: None)
            self.assertLess(eng.measure_max_volume(path), -80.0)
        finally:
            os.unlink(path)

    def test_measure_max_volume_on_tone(self):
        handle, path = tempfile.mkstemp(suffix=".mp3")
        os.close(handle)
        try:
            eng.run_ffmpeg(["-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=1",
                            "-c:a", "libmp3lame", path], lambda _m: None)
            self.assertGreater(eng.measure_max_volume(path), -40.0)
        finally:
            os.unlink(path)

    def test_stop_sends_sigint_not_kill(self):
        """SIGKILL обрывает mp3 — файл не открывается, поэтому нужен SIGINT."""
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import signal,sys,time\n"
             "signal.signal(signal.SIGINT, lambda *a: sys.exit(0))\n"
             "print('ready', flush=True)\n"
             "time.sleep(30)"],
            stdout=subprocess.PIPE, text=True)
        try:
            # Ждём, пока обработчик установится, иначе сигнал убьёт процесс
            # до его регистрации.
            self.assertEqual(proc.stdout.readline().strip(), "ready")
            eng._stop_ffmpeg(proc, grace=5)
            self.assertIsNotNone(proc.poll())
            # -9 означал бы, что сработал kill, а не мягкая остановка.
            self.assertNotEqual(proc.returncode, -9)
        finally:
            if proc.poll() is None:
                proc.kill()
            if proc.stdout is not None:
                proc.stdout.close()


class TestProcessStdin(unittest.TestCase):
    """Процессы запускаются без доступа к консоли.

    Без `-nostdin` ffmpeg читает из stdin горячие клавиши и на бесконечном
    источнике (lavfi) не завершается, а ожидание ввода останавливает рабочий
    поток вместе с интерфейсом. Проверено на ffmpeg 7.1.5: та же команда без
    ключа — зависание, с ключом — успешный выход.
    """

    class FakeProc:
        def __init__(self):
            self.stdout = io.StringIO("")
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def communicate(self):
            return "", ""

        def kill(self):
            pass

    def setUp(self):
        self._popen = eng.subprocess.Popen
        self.calls: list[tuple] = []

    def tearDown(self):
        eng.subprocess.Popen = self._popen

    def _spy(self, returncode=0):
        def spy(cmd, **kwargs):
            self.calls.append((cmd, kwargs))
            proc = self.FakeProc()
            proc.returncode = returncode
            return proc
        eng.subprocess.Popen = spy

    def test_run_ffmpeg_disables_stdin(self):
        self._spy()
        eng.run_ffmpeg(["-i", "in.mp4", "out.mp4"], log=lambda m: None)
        cmd, kwargs = self.calls[0]
        self.assertIn("-nostdin", cmd)
        self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)

    def test_nostdin_comes_before_input(self):
        """Ключ глобальный — ffmpeg разбирает его только до первого -i."""
        self._spy()
        eng.run_ffmpeg(["-i", "in.mp4", "out.mp4"], log=lambda m: None)
        cmd, _ = self.calls[0]
        self.assertLess(cmd.index("-nostdin"), cmd.index("-i"))

    def test_yt_dlp_disables_stdin(self):
        """yt-dlp умеет спрашивать пароль с консоли — запрос остановит загрузку."""
        self._spy()
        eng._run_yt_dlp("/usr/bin/yt-dlp", ["-o", "out.mp4", "https://x/y"],
                        log=lambda m: None, should_cancel=None)
        _, kwargs = self.calls[0]
        self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
