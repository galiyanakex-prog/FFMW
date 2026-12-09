"""GUI-конвертер медиафайлов на базе FFmpeg.

Интерфейс: выбор входного файла, строки инструментов (одна видна сразу,
остальные добавляются кнопкой «+»), параметры выбранного инструмента рядом,
выбор файла результата, запуск цепочки преобразований и лог команд FFmpeg.
"""

from __future__ import annotations

import os
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from urllib.parse import unquote, urlparse

import ffmpeg_engine as eng

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".wmv",
             ".mpg", ".mpeg", ".ts"}
AUDIO_EXT = {".mp3", ".aac", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".wma"}
FILE_TYPES = [
    ("Медиафайлы", sorted(VIDEO_EXT | AUDIO_EXT)),
    ("Видео", sorted(VIDEO_EXT)),
    ("Аудио", sorted(AUDIO_EXT)),
    ("Все файлы", ["*"]),
]

TOOLS = ["Обрезка", "Конвертация", "Склеивание", "Громкость", "Скорость",
         "Запись звука"]
EMPTY_TOOL = "— не выбран —"
TOOL_CHOICES = [EMPTY_TOOL, *TOOLS]

# Разумный предел: больше десяти строк скачивания в одной панели уже нечитаемо.
MAX_DOWNLOAD_ROWS = 10

# Сколько строк журнала видно при запуске. Дальше высоту журнала задаёт
# пользователь, перетаскивая разделитель между панелями и журналом.
LOG_DEFAULT_LINES = 5

# Вариант «Конечного формата»: картинку выкинуть, оставить только звук.
# Название подчёркивает разницу с «Без видео»: здесь дорожка удаляется, а там
# заменяется чёрным экраном.
# Пустое значение понимает движок (см. eng.AUDIO_ONLY_FORMAT).
AUDIO_ONLY_CHOICE = "— только звук (убрать видео) —"

# Разумный предел: больше десяти шагов в одном окне уже нечитаемо.
MAX_ROWS = 10


class RowPanel(ttk.Frame):
    """Одна строка: выпадающий список инструмента + набор фреймов параметров.

    Каждый список содержит полный перечень инструментов; показывается только
    тот фрейм параметров, который соответствует выбранному значению.
    """

    def __init__(self, master, index: int, on_change, on_pick_file,
                 on_remove=None, on_record=None) -> None:
        super().__init__(master, style="Row.TFrame")
        self.index = index
        self._on_change = on_change
        self._on_pick_file = on_pick_file
        self._on_record_cb = on_record

        self.var = tk.StringVar(value=EMPTY_TOOL)
        self.frames: dict[str, ttk.Frame] = {}
        # Качество хранится отдельно для каждого инструмента: цепочка может
        # обрезать в «Низком», а финальную конвертацию делать в «Максимальном».
        self.video_quality: dict[str, tk.StringVar] = {}
        self.audio_quality: dict[str, tk.StringVar] = {}
        self.combo_video_quality: dict[str, ttk.Combobox] = {}
        self.combo_audio_quality: dict[str, ttk.Combobox] = {}
        # Профили качества: по ним пересобираются списки при смене исходника.
        self.video_profile: dict[str, type] = {}
        self.audio_profile: dict[str, type] = {}
        # Какие дорожки есть в исходном файле — по ним гасятся списки качества.
        self._has_video = True
        self._has_audio = True

        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)

        self.title = ttk.Label(self, text=f"Инструмент {index + 1}:",
                               style="RowLabel.TLabel")
        self.title.grid(row=0, column=0, padx=(0, 6), sticky="w")
        self.combo = ttk.OptionMenu(self, self.var, EMPTY_TOOL, *TOOL_CHOICES,
                                    command=self._changed)
        self.combo.config(width=14)
        self.combo.grid(row=0, column=1, sticky="w")

        # Кнопка «−» появляется только у строк, добавленных кнопкой «+»:
        # базовая строка остаётся, чтобы окно не осталось совсем без шагов.
        self.remove_btn = None
        if on_remove is not None:
            self.remove_btn = ttk.Button(self, text="−", width=3,
                                         command=on_remove)
            self.remove_btn.grid(row=0, column=2, padx=(6, 0), sticky="e")

        self._build_trim()
        self._build_convert()
        self._build_concat()
        self._build_volume()
        self._build_speed()
        self._build_record()

        # Реакция и на выбор из меню, и на программное изменение значения.
        self.var.trace_add("write", lambda *_: self._changed())
        self._changed(self.var.get())

    def set_index(self, index: int) -> None:
        """Перенумеровывает строку после добавления или удаления соседа."""
        self.index = index
        self.title.config(text=f"Инструмент {index + 1}:")

    # ---------------------------------------------------------------- строки
    def _add_quality_controls(self, frame: ttk.Frame, tool: str, row: int,
                              column: int,
                              video_profile=eng.VideoQuality,
                              audio_profile=eng.AudioQuality) -> None:
        """Добавляет в фрейм инструмента пару «Качество видео / Качество звука».

        Списки берёт из классов-профилей движка (`eng.VideoQuality`,
        `eng.AudioQuality` и их наследников), поэтому набор вариантов у всех
        инструментов обязан одинаковым — расхождение возможно только там, где
        его сознательно задаёт наследник (см. `eng.VolumeVideoQuality`).
        Доступность каждого списка зависит от дорожек исходника
        (см. `set_streams`): в аудиофайле выбор качества видео не нужен.
        """
        ttk.Label(frame, text="Качество видео:").grid(
            row=row, column=column, sticky="w", pady=(4, 0))
        video_var = tk.StringVar(value=video_profile.default)
        video_combo = ttk.Combobox(frame, textvariable=video_var, width=12,
                                   state="readonly",
                                   values=video_profile.choices())
        video_combo.grid(row=row, column=column + 1, padx=(4, 12), pady=(4, 0))

        ttk.Label(frame, text="Качество звука:").grid(
            row=row, column=column + 2, sticky="w", pady=(4, 0))
        audio_var = tk.StringVar(value=audio_profile.default)
        audio_combo = ttk.Combobox(frame, textvariable=audio_var, width=12,
                                   state="readonly",
                                   values=audio_profile.choices())
        audio_combo.grid(row=row, column=column + 3, padx=(4, 0), pady=(4, 0))

        self.video_quality[tool] = video_var
        self.audio_quality[tool] = audio_var
        self.combo_video_quality[tool] = video_combo
        self.combo_audio_quality[tool] = audio_combo
        # Профиль нужен позже: по нему пересобираем values, когда у исходника
        # меняется набор дорожек.
        self.video_profile[tool] = video_profile
        self.audio_profile[tool] = audio_profile
        self._sync_quality_state(tool)

    def _available_choices(self, tool: str, stream: str) -> list[str]:
        """Пункты списка, осмысленные для текущих дорожек исходника.

        `ttk.Combobox` не умеет гасить отдельный пункт, поэтому недоступные
        варианты убираются из `values` целиком: пользователь не должен видеть
        «Без видео» в аудиофайле или «Без звука» там, где звука уже нет.
        """
        profile = (self.video_profile if stream == "video"
                   else self.audio_profile)[tool]
        choices = list(profile.choices())
        has_video = self._has_video
        if tool == "Конвертация" and (
                self._is_audio_only_convert()
                or self.fmt.get() in eng.AUDIO_FORMATS):
            has_video = False
        if stream == "video":
            # «Без видео» — режим только для видеофайлов (решение оператора).
            if not has_video:
                choices = [c for c in choices if c != eng.NO_VIDEO]
        elif not self._has_audio:
            choices = [c for c in choices if c != eng.NO_AUDIO]
        return choices

    def _apply_choices(self, tool: str, stream: str) -> None:
        """Пересобирает список и чинит выбранное значение, если оно исчезло."""
        profile = (self.video_profile if stream == "video"
                   else self.audio_profile)[tool]
        combo = (self.combo_video_quality if stream == "video"
                 else self.combo_audio_quality).get(tool)
        var = (self.video_quality if stream == "video"
               else self.audio_quality).get(tool)
        if combo is None or var is None:
            return
        choices = self._available_choices(tool, stream)
        if list(combo["values"]) != choices:
            combo.config(values=choices)
        if var.get() not in choices:
            var.set(profile.default if profile.default in choices
                    else choices[0])

    def _sync_quality_state(self, tool: str) -> None:
        """Гасит список качества, если соответствующей дорожки не будет на выходе.

        Для «Конвертации» ориентир — целевой формат (в аудиоформат видео не
        пишется), для остальных инструментов — дорожки исходного файла.
        """
        video_ok, audio_ok = self._has_video, self._has_audio
        if tool == "Конвертация":
            if self._is_audio_only_convert() or self.fmt.get() in eng.AUDIO_FORMATS:
                video_ok = False
            else:
                video_ok = self._has_video
        # У записи звука нет ни исходного файла, ни выбора качества:
        # параметры кодирования задаёт сам инструмент.
        if tool not in self.video_quality:
            return
        for stream, allowed in (("video", video_ok), ("audio", audio_ok)):
            self._apply_choices(tool, stream)
            combo = (self.combo_video_quality if stream == "video"
                     else self.combo_audio_quality).get(tool)
            if combo is not None:
                combo.config(state="readonly" if allowed else "disabled")
        if tool == "Громкость":
            self._sync_volume_controls()

    def _sync_volume_controls(self) -> None:
        """Без аудиодорожки менять громкость нечего — гасим поле и пресеты."""
        state = "normal" if self._has_audio else "disabled"
        for widget in (self.volume_entry, *self.volume_presets):
            widget.config(state=state)

    def set_streams(self, streams: "eng.Streams | None") -> None:
        """Сообщает строке, какие дорожки есть в выбранном исходном файле."""
        self._has_video = True if streams is None else streams.has_video
        self._has_audio = True if streams is None else streams.has_audio
        for tool in self.frames:
            self._sync_quality_state(tool)

    def _changed(self, _value: str | None = None) -> None:
        tool = self.var.get()
        for name, frame in self.frames.items():
            if name == tool:
                frame.grid(row=1, column=0, columnspan=2, sticky="w",
                           pady=(4, 0))
            else:
                frame.grid_remove()
        if callable(self._on_change):
            self._on_change()

    def _build_trim(self) -> None:
        frame = ttk.Frame(self)
        ttk.Label(frame, text="Начало:").grid(
            row=0, column=0, sticky="w")
        self.trim_start = ttk.Entry(frame, width=12)
        self.trim_start.grid(row=0, column=1, padx=6)
        self.trim_start.insert(0, "00:00:00")
        ttk.Label(frame, text="Конец:").grid(
            row=0, column=2, sticky="w")
        self.trim_end = ttk.Entry(frame, width=12)
        self.trim_end.grid(row=0, column=3, padx=(6, 12))
        self.trim_end.insert(0, "00:00:10")
        ttk.Label(frame, text="(ЧЧ:ММ:СС)",
                  style="Hint.TLabel").grid(row=0, column=4, sticky="w")
        self._add_quality_controls(frame, "Обрезка", row=1, column=0)
        self.frames["Обрезка"] = frame

    def _build_convert(self) -> None:
        frame = ttk.Frame(self)
        ttk.Label(frame, text="Конечный формат:").grid(row=0, column=0,
                                                       sticky="w")
        self.fmt = tk.StringVar(value="mp4")
        combo_fmt = ttk.Combobox(frame, textvariable=self.fmt, width=14,
                                 state="readonly",
                                 values=[AUDIO_ONLY_CHOICE,
                                         *sorted(eng.VIDEO_FORMATS),
                                         *sorted(eng.AUDIO_FORMATS)])
        combo_fmt.grid(row=0, column=1, padx=6)
        # Пустой формат меняет только набор дорожек, поэтому расширение
        # результата остаётся прежним — подсказка объясняет это с первого взгляда.
        # Текст статичный, поэтому он задан через text=: вложенный StringVar,
        # не сохранённый в атрибут, сборщик мусора мог бы отделить от виджета.
        self.convert_hint = ttk.Label(
            frame, text=self._convert_hint_text(), style="Hint.TLabel")
        self.convert_hint.grid(row=0, column=2, sticky="w")
        # Качество теперь задаётся общими списками ниже (см. _add_quality_controls).
        self._add_quality_controls(frame, "Конвертация", row=1, column=0)
        self.fmt.trace_add("write", lambda *_: self._format_changed())
        self.frames["Конвертация"] = frame

    @staticmethod
    def _convert_hint_text() -> str:
        return (f"«{AUDIO_ONLY_CHOICE}» — удалить картинку; "
                f"«{eng.NO_VIDEO}» в качестве — заменить её чёрным экраном")

    def _is_audio_only_convert(self) -> bool:
        """Выбран ли режим «только звук» (явный вариант или пустой формат)."""
        return self.fmt.get().strip() in (AUDIO_ONLY_CHOICE,
                                          eng.AUDIO_ONLY_FORMAT)

    def _format_changed(self) -> None:
        self._sync_quality_state("Конвертация")
        if callable(self._on_change):
            self._on_change()

    def _build_concat(self) -> None:
        frame = ttk.Frame(self)
        ttk.Label(frame, text="Дополнительные файлы:").grid(
            row=0, column=0, sticky="nw")
        self.extra_files: list[str] = []
        # У каждого файла своя кнопка выбора; «+» добавляет следующую кнопку.
        self.picker_frame = ttk.Frame(frame)
        self.picker_frame.grid(row=0, column=1, sticky="w", padx=(6, 0))
        self.file_label = ttk.Label(frame, text="", style="Hint.TLabel")
        self.file_label.grid(row=1, column=1, sticky="w", pady=(3, 0))
        self._add_quality_controls(frame, "Склеивание", row=2, column=0)
        self.frames["Склеивание"] = frame
        self._refresh_files()

    def _refresh_files(self) -> None:
        """Перерисовывает кнопки: по одной на каждый файл и одну «+» в конце."""
        for child in self.picker_frame.winfo_children():
            child.destroy()
        for index, path in enumerate(self.extra_files):
            slot = ttk.Frame(self.picker_frame)
            slot.grid(row=index, column=0, columnspan=2, pady=1, sticky="w")
            ttk.Button(slot, text=os.path.basename(path) or "— не выбран —",
                       width=22,
                       command=lambda i=index: self._pick(i)).grid(row=0, column=0)
            ttk.Button(slot, text="×", width=3,
                       command=lambda i=index: self._remove(i)).grid(
                row=0, column=1, padx=(3, 0))
        ttk.Button(self.picker_frame, text="+", width=3,
                   command=self._add).grid(row=len(self.extra_files), column=0,
                                           pady=1, sticky="w")
        chosen = [p for p in self.extra_files if p]
        self.file_label.config(
            text="порядок: исходный файл, затем "
                 + " → ".join(os.path.basename(p) for p in chosen)
            if chosen else "склейка идёт после выбранного исходного файла")
        if callable(self._on_change):
            self._on_change()

    def _pick(self, index: int) -> None:
        path = self._on_pick_file()
        if not path:
            return
        if index < len(self.extra_files):
            self.extra_files[index] = path
        else:
            self.extra_files.append(path)
        self._refresh_files()

    def _add(self) -> None:
        """Кнопка «+» добавляет следующую кнопку выбора файла."""
        self.extra_files.append("")
        self._refresh_files()

    def _remove(self, index: int) -> None:
        if 0 <= index < len(self.extra_files):
            del self.extra_files[index]
        self._refresh_files()

    def _build_volume(self) -> None:
        frame = ttk.Frame(self)
        ttk.Label(frame, text="Громкость:").grid(row=0, column=0, sticky="w")
        self.volume = tk.StringVar(value="1.5")
        self.volume_entry = ttk.Entry(frame, textvariable=self.volume, width=10)
        self.volume_entry.grid(row=0, column=1, padx=6)
        # Пресеты запоминаем: без аудиодорожки гасить нужно и их тоже.
        self.volume_presets: list[ttk.Button] = []
        for value in ("0.5", "1.0", "1.5", "2.0"):
            button = ttk.Button(frame, text=value, width=5,
                                command=lambda v=value: self.volume.set(v))
            button.grid(row=0, column=2, padx=2)
            self.volume_presets.append(button)
        ttk.Label(frame, text="(1.0 = без изменений; можно %: 150%)",
                  style="Hint.TLabel").grid(row=0, column=3, padx=(8, 0))
        # У громкости картинку можно не трогать — добавляем вариант «copy».
        self._add_quality_controls(
            frame, "Громкость", row=1, column=0,
            video_profile=eng.VolumeVideoQuality)
        self.frames["Громкость"] = frame

    def _build_speed(self) -> None:
        frame = ttk.Frame(self)
        ttk.Label(frame, text="Скорость:").grid(row=0, column=0, sticky="w")
        self.speed = tk.StringVar(value="1.25")
        ttk.Entry(frame, textvariable=self.speed, width=10).grid(
            row=0, column=1, padx=6)
        for value in ("0.5", "1.0", "1.25", "1.5", "2.0"):
            ttk.Button(frame, text=value, width=5,
                       command=lambda v=value: self.speed.set(v)).grid(
                row=0, column=2, padx=2)
        ttk.Label(frame, text="(множитель: 2.0 = вдвое быстрее)",
                  style="Hint.TLabel").grid(row=0, column=3, padx=(8, 0))
        self._add_quality_controls(frame, "Скорость", row=1, column=0)
        self.frames["Скорость"] = frame

    def _build_record(self) -> None:
        frame = ttk.Frame(self)

        self.record_silence = tk.BooleanVar(value=True)
        ttk.Radiobutton(frame, text="Обрезка тишины (автостоп)",
                        variable=self.record_silence, value=True,
                        command=self._sync_record_mode).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(frame, text="Ручной режим (до кнопки «Стоп»)",
                        variable=self.record_silence, value=False,
                        command=self._sync_record_mode).grid(
            row=1, column=0, columnspan=3, sticky="w")

        ttk.Label(frame, text="Порог тишины, dB:").grid(
            row=2, column=0, sticky="w", pady=(6, 0))
        self.record_db = tk.StringVar(value="-50")
        self.record_db_entry = ttk.Entry(frame, textvariable=self.record_db,
                                        width=8)
        self.record_db_entry.grid(row=2, column=1, padx=6, pady=(6, 0))

        ttk.Label(frame, text="Тишина до стопа, с:").grid(
            row=3, column=0, sticky="w")
        self.record_hold = tk.StringVar(value="2")
        self.record_hold_entry = ttk.Entry(frame, textvariable=self.record_hold,
                                           width=8)
        self.record_hold_entry.grid(row=3, column=1, padx=6)

        ttk.Label(frame, text="Источник:").grid(row=4, column=0, sticky="w")
        self.record_source = tk.StringVar(value="")
        self.record_source_combo = ttk.Combobox(
            frame, textvariable=self.record_source, width=44, state="readonly")
        self.record_source_combo.grid(row=4, column=1, columnspan=2, padx=6,
                                      sticky="w")

        ttk.Label(frame, text="Предел записи (пусто — без предела):").grid(
            row=5, column=0, sticky="w", pady=(6, 0))
        self.record_limit = tk.StringVar(value="")
        ttk.Entry(frame, textvariable=self.record_limit, width=8).grid(
            row=5, column=1, padx=6, pady=(6, 0), sticky="w")

        ttk.Label(frame,
                  text="Пишется весь системный звук — то, что играет в "
                       "браузере или плеере. Запись идёт в реальном времени.",
                  style="Hint.TLabel").grid(row=6, column=0, columnspan=4,
                                            sticky="w", pady=(6, 0))

        # Запись запускается своей кнопкой: она идёт в реальном времени и не
        # может ждать очереди шагов «Преобразовать».
        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.record_btn = ttk.Button(
            buttons, text="● Начать запись", width=18,
            command=lambda: self._on_record(True))
        self.record_btn.grid(row=0, column=0)
        self.record_stop_btn = ttk.Button(
            buttons, text="■ Стоп", width=10, state="disabled",
            command=lambda: self._on_record(False))
        self.record_stop_btn.grid(row=0, column=1, padx=(6, 0))
        self.record_status = ttk.Label(buttons, text="", style="Hint.TLabel")
        self.record_status.grid(row=0, column=2, padx=(10, 0))

        # Причина, по которой запись недоступна: иначе кнопка выглядит
        # рабочей, а нажатие приводит к окну с ошибкой.
        self.record_hint = ttk.Label(frame, text="", style="Hint.TLabel")
        self.record_hint.grid(row=8, column=0, columnspan=4, sticky="w",
                              pady=(4, 0))

        self._refresh_record_sources()
        self._sync_record_mode()
        self.frames["Запись звука"] = frame

    def _on_record(self, start: bool) -> None:
        if self._on_record_cb is None:
            return
        self._on_record_cb(self, start)

    def set_recording(self, active: bool, status: str = "") -> None:
        """Переключает кнопки записи и показывает состояние."""
        self.record_btn.config(
            state="disabled" if active or not self.record_available else "normal")
        self.record_stop_btn.config(state="normal" if active else "disabled")
        self.record_status.config(text=status)

    def set_level(self, level: float) -> None:
        """Показывает текущую громкость записи.

        Без этого индикатора легко записать тишину: кнопка нажата, надпись
        «идёт запись» есть, а звук на нуле в браузере — и это выясняется
        только после автостопа.
        """
        self.record_status.config(
            text=f"● идёт запись… {eng.format_level_db(level)}")

    def _refresh_record_sources(self) -> None:
        """Заполняет список источников и гасит запись, если её нет."""
        try:
            sources = eng.list_monitor_sources()
            default = eng.default_monitor_source()
        except eng.EngineError:
            sources, default = [], ""
        self.record_source_combo.config(values=sources)
        if sources:
            current = self.record_source.get().strip()
            self.record_source.set(current if current in sources else default)
        self.record_available = bool(sources)
        self.record_source_combo.config(
            state="readonly" if self.record_available else "disabled")
        self.record_btn.config(
            state="normal" if self.record_available else "disabled")
        self.record_hint.config(
            text="" if self.record_available else
            "Запись недоступна: не найдена звуковая система с monitor-"
            "источником. Нужны pactl и PipeWire либо PulseAudio.")

    def _sync_record_mode(self) -> None:
        """Порог и выдержка тишины нужны только в режиме автостопа."""
        state = "normal" if self.record_silence.get() else "disabled"
        self.record_db_entry.config(state=state)
        self.record_hold_entry.config(state=state)

    # ---------------------------------------------------------------- шаги
    def build_step(self) -> object:
        tool = self.var.get()
        if tool == "Обрезка":
            return eng.TrimStep(
                start=eng.parse_time(self.trim_start.get()),
                end=eng.parse_time(self.trim_end.get()),
                video_quality=self.video_quality["Обрезка"].get(),
                audio_quality=self.audio_quality["Обрезка"].get(),
            )
        if tool == "Конвертация":
            # «— только звук —» превращается в пустой формат: движок вырежет
            # видеодорожку, а контейнер возьмёт из расширения результата.
            fmt = (eng.AUDIO_ONLY_FORMAT
                   if self._is_audio_only_convert()
                   else self.fmt.get().strip().lstrip("."))
            return eng.ConvertStep(
                fmt=fmt,
                video_quality=self.video_quality["Конвертация"].get(),
                audio_quality=self.audio_quality["Конвертация"].get(),
            )
        if tool == "Склеивание":
            return eng.ConcatStep(
                files=[p for p in self.extra_files if p],
                video_quality=self.video_quality["Склеивание"].get(),
                audio_quality=self.audio_quality["Склеивание"].get(),
            )
        if tool == "Громкость":
            return eng.VolumeStep(
                value=eng.normalize_volume(self.volume.get()),
                video_quality=self.video_quality["Громкость"].get(),
                audio_quality=self.audio_quality["Громкость"].get(),
            )
        if tool == "Скорость":
            return eng.SpeedStep(
                factor=eng.parse_factor(self.speed.get()),
                video_quality=self.video_quality["Скорость"].get(),
                audio_quality=self.audio_quality["Скорость"].get(),
            )
        if tool == "Запись звука":
            return eng.RecordStep(
                mode=(eng.RECORD_MODE_SILENCE if self.record_silence.get()
                      else eng.RECORD_MODE_MANUAL),
                silence_db=eng.parse_silence_db(self.record_db.get()),
                silence_seconds=eng.parse_factor(self.record_hold.get()),
                max_seconds=eng.parse_seconds_or_zero(self.record_limit.get()),
                source=self.record_source.get().strip(),
            )
        return None


class DownloadRowPanel(ttk.Frame):
    """Одна строка загрузки: ссылка, вариант, куда сохранить, своя кнопка «Скачать».

    Строки полностью независимы: у каждой свой список вариантов с сайта, своё
    имя файла и свой рабочий поток. Поэтому несколько ссылок можно запустить
    одну за другой, и они будут качаться одновременно, не мешая друг другу:
    ошибка или отмена одной строки не затрагивает остальные.
    """

    def __init__(self, master, app: "App", index: int,
                 on_remove=None) -> None:
        super().__init__(master, style="Row.TFrame")
        self.app = app
        self.index = index
        # Варианты, полученные с сайта именно для этой ссылки.
        self.options: list[eng.FormatOption] = []
        self.worker: threading.Thread | None = None
        self.cancel_event = threading.Event()
        self.formats_loading = False
        self.job: eng.DownloadRow | None = None

        self.url_var = tk.StringVar()
        self.variant_var = tk.StringVar(value=eng.DOWNLOAD_BEST)
        self.target_var = tk.StringVar()
        self.status_var = tk.StringVar(value="")

        self.columnconfigure(1, weight=1)

        self.title = ttk.Label(self, text=f"Ссылка {index + 1}:",
                               style="RowLabel.TLabel")
        self.title.grid(row=0, column=0, sticky="w")
        self.entry_url = ttk.Entry(self, textvariable=self.url_var)
        self.entry_url.grid(row=0, column=1, sticky="ew", padx=(0, 6),
                            pady=(0, 3))
        ttk.Button(self, text="Вставить", width=9,
                   command=self.paste_url).grid(row=0, column=2, padx=(0, 6),
                                                pady=(0, 3))
        self.formats_btn = ttk.Button(self, text="Показать варианты", width=15,
                                      command=self.load_formats,
                                      state="disabled")
        self.formats_btn.grid(row=0, column=3, pady=(0, 3))

        ttk.Label(self, text="Вариант:").grid(row=1, column=0, sticky="w")
        self.variant_combo = ttk.Combobox(self, textvariable=self.variant_var,
                                          width=44, state="readonly",
                                          values=[eng.DOWNLOAD_BEST])
        self.variant_combo.grid(row=1, column=1, columnspan=3, sticky="ew",
                                pady=(0, 3))

        ttk.Label(self, text="Сохранить как:").grid(row=2, column=0, sticky="w")
        self.entry_target = ttk.Entry(self, textvariable=self.target_var)
        self.entry_target.grid(row=2, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(self, text="Файл…", width=9,
                   command=self.pick_target).grid(row=2, column=2, padx=(0, 6))
        self.download_btn = ttk.Button(self, text="Скачать", width=10,
                                       command=self.toggle_download,
                                       state="disabled")
        self.download_btn.grid(row=2, column=3, sticky="e")

        self.status_label = ttk.Label(self, textvariable=self.status_var,
                                      style="Hint.TLabel")
        self.status_label.grid(row=3, column=0, columnspan=4, sticky="w",
                               pady=(2, 0))

        # «×» есть только у добавленных строк: базовую убирать не от чего.
        self.remove_btn = None
        if on_remove is not None:
            self.remove_btn = ttk.Button(self, text="×", width=3,
                                         command=on_remove)
            self.remove_btn.grid(row=0, column=4, padx=(6, 0), sticky="ne")

        self.url_var.trace_add("write", lambda *_: self._update_buttons())
        self._update_buttons()

    # ------------------------------------------------------------- состояние
    def set_index(self, index: int) -> None:
        self.index = index
        self.title.config(text=f"Ссылка {index + 1}:")

    def is_busy(self) -> bool:
        return bool(self.worker and self.worker.is_alive())

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _update_buttons(self) -> None:
        """Кнопки активны, только когда в строке есть ссылка."""
        ready = bool(self.url_var.get().strip())
        if str(self.download_btn["state"]) not in ("normal", "active"):
            self.download_btn.config(state="normal" if ready else "disabled")
        elif not ready:
            self.download_btn.config(state="disabled")
        if not self.formats_loading:
            state = "normal" if ready else "disabled"
            if str(self.formats_btn["state"]) != state:
                self.formats_btn.config(state=state)

    def _set_downloading(self, busy: bool) -> None:
        """Кнопка «Скачать» во время работы становится кнопкой «Отмена»."""
        if busy:
            self.download_btn.config(text="Отмена", state="normal")
            self.formats_btn.config(state="disabled")
        else:
            self.download_btn.config(text="Скачать")
            self._update_buttons()

    # --------------------------------------------------------------- действия
    def paste_url(self) -> None:
        """Берёт ссылку из буфера обмена (если там текст)."""
        try:
            text = self.app.master.clipboard_get().strip()
        except tk.TclError:
            text = ""
        if text:
            self.url_var.set(text.splitlines()[0])

    def load_formats(self) -> None:
        """Спрашивает сайт, какие варианты доступны именно для этой ссылки."""
        url = self.url_var.get().strip()
        if not url or self.formats_loading:
            return
        self.formats_btn.config(state="disabled", text="Загрузка…")
        self.formats_loading = True
        self.options = []
        self.variant_var.set(eng.DOWNLOAD_BEST)
        self.variant_combo.config(values=[eng.DOWNLOAD_BEST])
        self.cancel_event.clear()

        def _load() -> None:
            try:
                options = eng.list_download_formats(
                    url, self.app.log, self.cancel_event.is_set)
                self.app.log_queue.put(("formats", self, options))
            except eng.EngineError as exc:
                self.app.log_queue.put(("formats_failed", self, str(exc)))
            except Exception as exc:  # noqa: BLE001 - показываем всё в лог
                self.app.log_queue.put(("formats_failed", self,
                                        f"Непредвиденная ошибка: {exc}"))

        threading.Thread(target=_load, daemon=True).start()

    def apply_formats(self, options: list) -> None:
        """Заполняет список вариантов; вызывается только из потока Tkinter."""
        self.formats_loading = False
        self.options = options
        labels = eng.format_choices(options)
        self.variant_combo.config(values=labels)
        self.variant_var.set(labels[0] if labels else eng.DOWNLOAD_BEST)
        self.formats_btn.config(state="normal", text="Показать варианты")
        if not options:
            self.app.log("Сайт не вернул список вариантов — "
                         "будет скачано лучшее доступное")

    def formats_failed(self, message: str) -> None:
        self.formats_loading = False
        self.formats_btn.config(state="normal", text="Показать варианты")
        self.set_status("✗ " + message)

    # ------------------------------------------------------- имя файла цели
    def extension(self) -> str:
        """Расширение файла по умолчанию: берём из варианта сайта."""
        option = eng.find_format(self.options, self.variant_var.get().strip())
        if option is not None and option.ext:
            return option.ext
        return "mp4"

    def default_target(self) -> str:
        prefix = "download" if self.index == 0 else f"download_{self.index + 1}"
        return os.path.join(self.app._home_dir(),
                            f"{prefix}.{self.extension()}")

    def pick_target(self) -> None:
        fmt = self.extension()
        initial = self.target_var.get() or self.default_target()
        path = filedialog.asksaveasfilename(
            title="Куда сохранить загруженный файл",
            initialdir=os.path.dirname(initial) or self.app._home_dir(),
            initialfile=os.path.basename(initial),
            defaultextension="." + fmt,
            filetypes=FILE_TYPES)
        if path:
            self.target_var.set(path)

    # ------------------------------------------------------------- загрузка
    def toggle_download(self) -> None:
        """Та же кнопка: пока не качаем — запускаем, иначе — отменяем."""
        if self.is_busy():
            self.cancel_event.set()
            self.set_status("отмена…")
            return
        self.start_download()

    def build_job(self) -> eng.DownloadRow:
        """Собирает параметры скачивания. Делается в потоке Tkinter: список
        вариантов менять из рабочего потока нельзя."""
        url = self.url_var.get().strip()
        if not url:
            raise eng.EngineError("Укажите ссылку для загрузки")
        target = self.target_var.get().strip() or self.default_target()
        option = eng.find_format(self.options, self.variant_var.get().strip())
        format_spec, merge_ext, remux_ext = eng.plan_download(option, target)
        return eng.DownloadRow(url=url, format_spec=format_spec,
                               merge_ext=merge_ext, remux_ext=remux_ext,
                               output_path=target,
                               variant_label=self.variant_var.get().strip())

    def start_download(self) -> None:
        if self.is_busy():
            return
        try:
            job = self.build_job()
        except eng.EngineError as exc:
            messagebox.showerror("Ошибка", str(exc))
            return

        self.job = job
        self.cancel_event.clear()
        self.app.log("=" * 68)
        self.app.log(f"Загрузка {self.index + 1}: {job.url}")
        self._set_downloading(True)
        self.set_status("скачивание…")
        self.app._download_started()
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    def _worker(self) -> None:
        # run_download_row сам превращает ошибки в статус строки, поэтому
        # отмена или битая ссылка одной закачки не роняют этот поток.
        eng.run_download_row(self.job, self.app.log, self.cancel_event.is_set)
        self.app.log_queue.put(("download_row", self, self.job))

    def apply_result(self, job: "eng.DownloadRow") -> None:
        """Применяет итог загрузки. Вызывается только из потока Tkinter."""
        self._set_downloading(False)
        if job.status == "done":
            self.set_status("✓ " + job.downloaded_path)
        else:
            self.set_status("✗ " + (job.error or "ошибка"))


class App(ttk.Frame):
    def __init__(self, master: tk.Tk) -> None:
        super().__init__(master, padding=12)
        self.master = master
        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.source_info: eng.Streams | None = None
        # Имя результата подставлено автоматически и ещё не правилось вручную.
        self._target_auto = True
        # Флаг на время программной установки пути, чтобы не спутать её с правкой.
        self._updating_target = False

        self._active_downloads = 0
        self._progress_running = False

        # Запись звука идёт своим потоком: она длится в реальном времени и не
        # должна занимать очередь шагов «Преобразовать».
        self.record_thread: threading.Thread | None = None
        self.record_event = threading.Event()
        self.record_row = None

        self._setup_style()
        self._build_ui()
        self.rows[0].var.set("Обрезка")
        self.rows[0]._changed()
        self._alive = True
        self._inspect_job: str | None = None
        # Путь можно и вставить вручную — тогда проверяем файл с задержкой.
        self.source_var.trace_add("write", lambda *_: self._on_source_change())
        self.target_var.trace_add("write", lambda *_: self._on_target_change())
        self._after_id = self.after(150, self._drain_log)

    def _on_source_change(self) -> None:
        self._update_run_state()
        if self._inspect_job is not None:
            try:
                self.after_cancel(self._inspect_job)
            except Exception:  # noqa: BLE001 - окно могло закрыться
                pass
        self._inspect_job = self.after(500, self._inspect_source_async)

    def _inspect_source_async(self) -> None:
        self._inspect_job = None
        path = self.source_var.get().strip()
        if path and os.path.isfile(path):
            self._inspect_source(path, silent=True)
        elif path:
            self.info_var.set("файл не найден")

    def shutdown(self) -> None:
        """Останавливает цикл журнала перед уничтожением окна."""
        self._alive = False
        self.cancel_event.set()
        # Запись может идти минутами: без остановки поток переживёт окно.
        self.record_event.set()
        self.cancel_downloads()
        for job in (self._after_id, self._inspect_job):
            if job is None:
                continue
            try:
                self.after_cancel(job)
            except Exception:  # noqa: BLE001 - окно уже могло быть разрушено
                pass

    # ------------------------------------------------------------------- UI
    def _setup_style(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Sans", 12, "bold"))
        style.configure("Hint.TLabel", foreground="#6a737d")
        style.configure("Row.TFrame", padding=(0, 4))
        style.configure("RowLabel.TLabel", width=14)
        style.configure("Run.TButton", font=("Sans", 10, "bold"))
        style.configure("TLabelframe", padding=8)

    def _build_ui(self) -> None:
        ttk.Label(self, text="FFMW - FFmpeg Media Wizard",
                  style="Title.TLabel").grid(row=0, column=0, sticky="w")

        # --- перетаскиваемый разделитель: пользователь сам решает, сколько
        # места отдать панелям, а сколько — журналу. Раньше пропорция была
        # жёстко задана весами строк грида и менялась только правкой кода.
        self._paned = ttk.Panedwindow(self, orient="vertical")
        self._paned.grid(row=1, column=0, sticky="nsew", pady=(8, 4))

        # --- прокручиваемая область: все панели, которые могут разрастись
        # (строки скачивания и строки инструментов), живут внутри canvas с
        # ползунком справа и прокруткой колесом мыши. Кнопки и журнал
        # закреплены вне скролла — они всегда на виду.
        scroll_area = ttk.Frame(self._paned)
        scroll_area.columnconfigure(0, weight=1)
        scroll_area.rowconfigure(0, weight=1)
        self._canvas = tk.Canvas(scroll_area, highlightthickness=0, bd=0)
        self._vscroll = ttk.Scrollbar(scroll_area, orient="vertical",
                                      command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vscroll.set)
        self._canvas.grid(row=0, column=0, sticky="nsew")
        self._vscroll.grid(row=0, column=1, sticky="ns")
        body = ttk.Frame(self._canvas)
        self._body_window = self._canvas.create_window((0, 0), window=body,
                                                       anchor="nw")
        body.bind("<Configure>", self._on_body_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._paned.add(scroll_area, weight=3)

        # --- загрузка по ссылке (отдельные строки, каждая — своя закачка)
        download_box = ttk.Labelframe(
            body, text="Скачать по ссылке (YouTube, VK Video и др.)")
        download_box.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        download_box.columnconfigure(0, weight=1)
        ttk.Label(download_box,
                  text="можно запустить несколько загрузок параллельно",
                  style="Hint.TLabel").grid(row=0, column=0, sticky="w",
                                            padx=4, pady=(2, 4))

        self._downloads_box = ttk.Frame(download_box)
        self._downloads_box.grid(row=1, column=0, sticky="ew")
        self._downloads_box.columnconfigure(0, weight=1)
        self.download_rows: list[DownloadRowPanel] = []
        self._add_download_btn = ttk.Button(
            download_box, text="+", width=3, command=self._add_download_row)
        self._add_download_row()

        # --- входной файл
        input_box = ttk.Labelframe(body, text="Исходный файл")
        input_box.grid(row=1, column=0, sticky="ew", pady=(8, 4))
        input_box.columnconfigure(0, weight=1)
        self.source_var = tk.StringVar()
        self.source_var_entry = ttk.Entry(input_box,
                                          textvariable=self.source_var)
        self.source_var_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(input_box, text="Вставить", width=9,
                   command=self.paste_source).grid(row=0, column=1,
                                                   padx=(0, 6))
        ttk.Button(input_box, text="Поиск…", width=10,
                   command=self.pick_source).grid(row=0, column=2)
        self.info_var = tk.StringVar(value="файл не выбран")
        ttk.Label(input_box, textvariable=self.info_var,
                  style="Hint.TLabel").grid(row=1, column=0, columnspan=3,
                                            sticky="w", pady=(4, 0))

        # --- инструменты
        self._tools_box = ttk.Labelframe(
            body, text="Инструменты (шаги выполняются сверху вниз)")
        self._tools_box.grid(row=2, column=0, sticky="ew", pady=4)
        self._tools_box.columnconfigure(0, weight=1)
        self.rows: list[RowPanel] = []
        self._add_row_btn = ttk.Button(
            self._tools_box, text="+", width=3, command=self._add_row)
        self._add_row()

        # --- выход
        output_box = ttk.Labelframe(body, text="Результат")
        output_box.grid(row=3, column=0, sticky="ew", pady=4)
        output_box.columnconfigure(0, weight=1)
        self.target_var = tk.StringVar()
        ttk.Entry(output_box, textvariable=self.target_var).grid(
            row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(output_box, text="Сохранить как…", width=14,
                   command=self.pick_target).grid(row=0, column=1)

        body.columnconfigure(0, weight=1)

        # --- лог (второй pane разделителя: высоту задаёт пользователь мышью)
        self._log_box = ttk.Labelframe(self._paned, text="Журнал")
        log_box = self._log_box
        log_box.columnconfigure(0, weight=1)
        log_box.rowconfigure(0, weight=1)
        self.log_text = tk.Text(log_box, height=LOG_DEFAULT_LINES, wrap="word",
                                background="#1e1f22", foreground="#d7dae0",
                                insertbackground="#d7dae0", relief="flat")
        scroll = ttk.Scrollbar(log_box, command=self.log_text.yview)
        self.log_text.config(yscrollcommand=scroll.set, state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self._paned.add(log_box, weight=2)

        # --- кнопки (вне скролла и вне разделителя: всегда на виду)
        buttons = ttk.Frame(self)
        buttons.grid(row=2, column=0, sticky="ew", pady=(4, 6))
        self.run_btn = ttk.Button(buttons, text="Преобразовать",
                                  style="Run.TButton", command=self.start)
        self.run_btn.grid(row=0, column=0, padx=(0, 6))
        self.cancel_btn = ttk.Button(buttons, text="Отмена", width=10,
                                     command=self.cancel, state="disabled")
        self.cancel_btn.grid(row=0, column=1)
        ttk.Button(buttons, text="Открыть папку", width=14,
                   command=self.reveal_target).grid(row=0, column=2, padx=6)
        self.progress = ttk.Progressbar(buttons, mode="indeterminate", length=180)
        self.progress.grid(row=0, column=3, sticky="ew")
        buttons.columnconfigure(3, weight=1)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Стартовую позицию разделителя выставляем, как только окно получит
        # настоящий размер: после first-layout, а не в after_idle (в момент
        # idle-задачи высота панели ещё равна 1, и расчёт не имеет смысла).
        self._sash_ready = False
        self._paned.bind("<Configure>", self._on_paned_configure)
        self.after_idle(self._init_sash)

        # Колесо мыши: bind_all ловит событие на любом дочернем виджете
        # (поля, списки, фреймы), поэтому прокрутка работает по всему окну.
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.bind_all("<Button-4>", self._on_mousewheel)
        self.bind_all("<Button-5>", self._on_mousewheel)

        self._update_run_state()

    # ----------------------------------------------------- прокрутка окна
    def _on_paned_configure(self, event) -> None:
        """Первый настоящий размер панели — самое время поставить разделитель.

        <Configure> приходит уже с реальной высотой (в отличие от after_idle,
        где высота ещё 1), поэтому стартовая позиция считается верно. Флаг
        не даёт перезаписать позицию, которую пользователь потом выберет сам.
        """
        if self._sash_ready or event.height <= 1:
            return
        self._init_sash()

    def _init_sash(self) -> None:
        """Ставит разделитель так, чтобы журналу досталось LOG_DEFAULT_LINES строк.

        Высота строки Text известна только после первой раскладки. Если окно
        слишком низкое, делим пополам — разделитель всё равно останется
        перетаскиваемым.
        """
        try:
            self._paned.update_idletasks()
            height = self._paned.winfo_height()
            if height <= 1:
                return
            # Берём именно требуемую (минимальную) высоту журнала: она равна
            # LOG_DEFAULT_LINES строкам текста плюс рамка и заголовок панели.
            # Фактическая высота уже растянута разделителем и для расчёта
            # стартовой позиции не годится.
            wanted = self._log_box.winfo_reqheight()
            position = height - wanted
            # Оставляем место обеим половинам, иначе разделитель «уедет» в край.
            position = max(60, min(position, height - 60))
            self._paned.sashpos(0, position)
            self._sash_ready = True
        except tk.TclError:  # окно ещё не готово — оставляем раскладку по весам
            pass

    def _log_line_height(self) -> int:
        """Высота одной строки текста журнала в пикселях."""
        font = self.log_text.cget("font")
        try:
            metrics = tkfont.Font(font=font).metrics("linespace")
        except (tk.TclError, AttributeError):
            metrics = 0
        return metrics or 15

    def _on_body_configure(self, _event=None) -> None:
        """Высота внутреннего фрейма меняется — обновляем область прокрутки."""
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_canvas_configure(self, event) -> None:
        """Внутренний фрейм растягивается на всю ширину canvas."""
        self._canvas.itemconfigure(self._body_window, width=event.width)

    def _on_mousewheel(self, event) -> None:
        """Крутит общую область. Над журналом и списками — их собственная."""
        widget = event.widget
        # Выпадающий список Combobox живёт в отдельном toplevel: там колесо
        # должно работать по самому списку, а не по нашей странице.
        if not self._belongs_to(widget, self):
            return
        # Внутри текстового журнала и списков колесо должно прокручивать их
        # самих, а не всю страницу.
        if self._belongs_to(widget, self.log_text):
            return
        if isinstance(widget, (tk.Text, tk.Listbox)):
            return
        if event.num == 4:
            delta = -1
        elif event.num == 5:
            delta = 1
        else:
            delta = -1 if event.delta > 0 else 1
        first, last = self._canvas.yview()
        if first <= 0.0 and last >= 1.0:
            return  # прокручивать нечего
        self._canvas.yview_scroll(delta, "units")

    @staticmethod
    def _belongs_to(widget, parent) -> bool:
        """Является ли виджет потомком parent (для проверки области)."""
        current = widget
        while current is not None:
            if current is parent:
                return True
            current = getattr(current, "master", None)
        return False

    # ------------------------------------------------- строки инструментов
    def _add_row(self) -> None:
        """Кнопка «+»: создаёт ещё одну строку инструмента."""
        if len(self.rows) >= MAX_ROWS:
            return
        index = len(self.rows)
        # Базовая строка остаётся всегда: без неё в окне не от чего оттолкнуться,
        # а «−» на последней строке позволил бы оставить цепочку пустой.
        removable = bool(self.rows)
        row = RowPanel(
            self._tools_box, index, self._update_run_state,
            self.pick_extra_file,
            on_remove=(lambda: self._remove_row(row)) if removable else None,
            on_record=self._toggle_record)
        self.rows.append(row)
        # Строка могла появиться уже после выбора исходника — передаём ей
        # известные дорожки, иначе списки качества будут неактуальны.
        row.set_streams(self.source_info)
        self._relayout_rows()
        self._update_run_state()

    def _remove_row(self, row: RowPanel) -> None:
        """Кнопка «−»: убирает строку и перенумеровывает оставшиеся."""
        if row not in self.rows or len(self.rows) <= 1:
            return
        self.rows.remove(row)
        row.destroy()
        self._relayout_rows()
        self._update_run_state()

    def _relayout_rows(self) -> None:
        """Заново раскладывает строки и кнопку «+», пересчитывая нумерацию."""
        for index, row in enumerate(self.rows):
            row.set_index(index)
            row.grid(row=index, column=0, sticky="ew", pady=2)
        self._add_row_btn.grid(row=len(self.rows), column=0, sticky="w",
                               pady=(2, 0))
        self._add_row_btn.config(state="normal"
                                 if len(self.rows) < MAX_ROWS else "disabled")

    # ------------------------------------------------------- загрузка по URL
    def _add_download_row(self) -> None:
        """Кнопка «+»: добавляет ещё одну независимую строку скачивания."""
        if len(self.download_rows) >= MAX_DOWNLOAD_ROWS:
            return
        index = len(self.download_rows)
        # Первая строка остаётся всегда: без неё панель повиснет пустой.
        removable = bool(self.download_rows)
        row = DownloadRowPanel(
            self._downloads_box, self, index,
            on_remove=(lambda: self._remove_download_row(row))
            if removable else None)
        self.download_rows.append(row)
        self._relayout_download_rows()

    def _remove_download_row(self, row: DownloadRowPanel) -> None:
        """Кнопка «×»: убирает строку. Идущую загрузку сначала останавливаем."""
        if row not in self.download_rows or len(self.download_rows) <= 1:
            return
        row.cancel_event.set()
        self.download_rows.remove(row)
        row.destroy()
        self._relayout_download_rows()

    def _relayout_download_rows(self) -> None:
        """Заново раскладывает строки скачивания и пересчитывает нумерацию."""
        for index, row in enumerate(self.download_rows):
            row.set_index(index)
            row.grid(row=index, column=0, sticky="ew", pady=2)
        self._add_download_btn.grid(row=len(self.download_rows), column=0,
                                    sticky="w", pady=(2, 0))
        self._add_download_btn.config(
            state="normal" if len(self.download_rows) < MAX_DOWNLOAD_ROWS
            else "disabled")

    def _download_started(self) -> None:
        """Счётчик активных загрузок: по нему включается общая полоса прогресса."""
        self._active_downloads += 1
        self._sync_progress()

    def _download_finished(self) -> None:
        self._active_downloads = max(0, self._active_downloads - 1)
        self._sync_progress()

    def cancel_downloads(self) -> None:
        """Отменяет все активные загрузки (кнопка «Отмена» внизу окна)."""
        for row in self.download_rows:
            if row.is_busy():
                row.cancel_event.set()
                row.set_status("отмена…")

    def _downloaded_paths(self) -> list:
        """Пути успешно скачанных файлов — они подставляются как исходники."""
        return [row.job.downloaded_path for row in self.download_rows
                if row.job and row.job.status == "done"
                and row.job.downloaded_path]

    # ----------------------------------------------------------- выбор файлов
    @staticmethod
    def _home_dir() -> str:
        """Каталог по умолчанию для диалогов выбора файлов.

        APP_DIR для deb-установки — это /usr/lib/ffmw: системный каталог,
        куда пользователь не пойдёт и где часто нет прав на запись.
        """
        return os.path.expanduser("~")

    def pick_source(self) -> None:
        path = filedialog.askopenfilename(title="Выберите файл для преобразования",
                                          initialdir=self._home_dir(),
                                          filetypes=FILE_TYPES)
        if not path:
            return
        # Проверка файла запустится по изменению значения (см. _on_source_change).
        self.source_var.set(path)

    def paste_source(self) -> None:
        """Вставляет путь к файлу из буфера обмена.

        Проверку файла делать не нужно: поле уже слушает изменения
        (см. `_on_source_change`), поэтому длительность и дорожки подтянутся
        сами, а на несуществующий путь появится «файл не найден».
        """
        try:
            text = self.master.clipboard_get()
        except tk.TclError:
            return
        path = self._clean_pasted_path(text)
        if path:
            self.source_var.set(path)

    @staticmethod
    def _clean_pasted_path(text: str) -> str:
        """Приводит скопированный путь к виду, понятному программе.

        Файловые менеджеры кладут в буфер `file:///home/u/%D0%92…`, терминал —
        строку в кавычках, а иногда копируется несколько строк сразу. Всё это
        надо свести к обычному локальному пути.
        """
        for line in (text or "").splitlines():
            candidate = line.strip().strip("'\"").strip()
            if candidate:
                break
        else:
            return ""
        if candidate.lower().startswith("file://"):
            # file:///home/u/a.mp4 → /home/u/a.mp4 (с раскодированием %20 и т.п.)
            parsed = urlparse(candidate)
            candidate = unquote(parsed.path) or unquote(candidate[7:])
        return candidate

    def _inspect_source(self, path: str, silent: bool = False) -> None:
        try:
            self.source_info = eng.probe_streams(path)
        except eng.EngineError as exc:
            self.source_info = None
            self.info_var.set("не удалось прочитать файл")
            if not silent:
                messagebox.showerror("Ошибка", str(exc))
            return
        duration = self._probe_duration(path)
        self.info_var.set(
            f"{self.source_info.describe()}, длительность {duration}")
        # Сообщаем строкам о наличии дорожек — гасим ненужные списки качества.
        for row in self.rows:
            row.set_streams(self.source_info)
        if self._target_auto or not self.target_var.get():
            # Новый исходник — заново подставляем имя на основе его названия.
            self._suggest_target(path)
        self._update_run_state()

    def _probe_duration(self, path: str) -> str:
        cmd = [eng.FFPROBE, "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", path]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return eng.format_time(float(result.stdout.strip()))
        except Exception:  # noqa: BLE001 - длительность только для справки
            return "неизвестна"

    def _suggest_target(self, source: str) -> None:
        steps = self._collect_steps(strict=False)
        ext = eng.output_extension([s for s in steps if s], source)
        base = os.path.splitext(os.path.basename(source))[0]
        self._set_target(os.path.join(os.path.dirname(source),
                                      f"{base}_out{ext}"), auto=True)

    def _set_target(self, path: str, auto: bool) -> None:
        """Ставит путь результата, не принимая его за ручную правку."""
        self._updating_target = True
        try:
            self.target_var.set(path)
        finally:
            self._updating_target = False
        self._target_auto = auto

    def _on_target_change(self) -> None:
        if self._updating_target:
            return
        # Пользователь вписал свой путь — больше не переписываем его.
        self._target_auto = False

    def _sync_target_extension(self) -> None:
        """Держит расширение авто-имени в согласии с выбранными инструментами."""
        if not self._target_auto:
            return
        source = self.source_var.get().strip()
        if not source:
            return
        ext = eng.output_extension(self._collect_steps(strict=False), source)
        current = self.target_var.get().strip()
        if not current:
            self._suggest_target(source)
            return
        if os.path.splitext(current)[1].lower() != ext.lower():
            self._set_target(os.path.splitext(current)[0] + ext, auto=True)

    def pick_extra_file(self) -> str | None:
        return filedialog.askopenfilename(title="Добавьте файл для склейки",
                                          initialdir=self._home_dir(),
                                          filetypes=FILE_TYPES)

    # -------------------------------------------------------------- запись
    def _toggle_record(self, row, start: bool) -> None:
        """Кнопки «Начать запись» / «Стоп» в строке инструмента."""
        if start:
            self.start_recording(row)
        else:
            self.stop_recording()

    def start_recording(self, row) -> None:
        if self.record_thread and self.record_thread.is_alive():
            return
        try:
            step = row.build_step()
            if not isinstance(step, eng.RecordStep):
                raise eng.EngineError("Выберите инструмент «Запись звука»")
            target = self._record_target(row)
        except eng.EngineError as exc:
            messagebox.showerror("Ошибка", str(exc))
            return

        self.record_row = row
        self.record_event.clear()
        row.set_recording(True, "● идёт запись…")
        self.log("=" * 68)
        self.log(f"Запись звука → {os.path.basename(target)}")
        self.log(f"Источник: {step.source or eng.default_monitor_source()}")
        self.progress.start(12)
        self.record_thread = threading.Thread(
            target=self._record_worker, args=(step, target), daemon=True)
        self.record_thread.start()

    def _record_target(self, row) -> str:
        """Куда писать: поле результата, а если оно занято — рядом с ним.

        Запись не должна затирать результат преобразования, поэтому при
        совпадении имён добавляется «_rec».
        """
        target = self.target_var.get().strip()
        if target:
            base, ext = os.path.splitext(target)
            if ext.lower() not in (".mp3", ".wav", ".flac", ".ogg"):
                ext = ".mp3"
            return f"{base}{ext}"
        folder = self._home_dir()
        return os.path.join(folder, "recording.mp3")

    def _record_worker(self, step, target: str) -> None:
        try:
            eng.record_audio(target, step, self.log,
                             self.record_event.is_set,
                             level_cb=self._on_record_level)
            self.log_queue.put(("record_done", target))
        except eng.EngineError as exc:
            kind = "record_cancel" if isinstance(exc, eng.CancelledError) else "record_error"
            self.log_queue.put((kind, str(exc)))

    def _on_record_level(self, level: float) -> None:
        """Уровень приходит из рабочего потока — только через очередь.

        Tkinter нельзя трогать из чужого потока, поэтому значение уходит
        сообщением, а надпись обновляет `_drain_log`.
        """
        self.log_queue.put(("record_level", level))

    def stop_recording(self) -> None:
        if self.record_thread and self.record_thread.is_alive():
            self.record_event.set()
            self.log("Останавливаю запись…")

    def _finish_record(self) -> None:
        """Возвращает интерфейс в обычное состояние после записи."""
        self._set_busy(False)
        if self.record_row is not None:
            self.record_row.set_recording(False, "")
            self.record_row = None

    def _reset_record_row(self) -> None:
        """Убирает «Запись звука» из цепочки после удачной записи.

        Иначе строка остаётся выбранной и при нажатии «Преобразовать» запись
        запустится снова — вместо обработки только что записанного файла.
        """
        for row in self.rows:
            if row.var.get() == "Запись звука":
                row.var.set(EMPTY_TOOL)

    def pick_target(self) -> None:
        steps = self._collect_steps(strict=False)
        ext = eng.output_extension([s for s in steps if s],
                                   self.source_var.get() or "x.mp4")
        initial = self.target_var.get() or os.path.join(
            os.path.dirname(self.source_var.get()) or self._home_dir(),
            f"result{ext}")
        path = filedialog.asksaveasfilename(title="Куда сохранить результат",
                                            initialfile=os.path.basename(initial),
                                            defaultextension=ext,
                                            filetypes=FILE_TYPES)
        if path:
            self.target_var.set(path)

    def reveal_target(self) -> None:
        folder = os.path.dirname(self.target_var.get()) or self._home_dir()
        try:
            subprocess.Popen(["xdg-open", folder], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            messagebox.showerror("Ошибка", f"Не удалось открыть папку: {exc}")

    # --------------------------------------------------------------- запуск
    def _collect_steps(self, strict: bool = True) -> list:
        steps = []
        for row in self.rows:
            tool = row.var.get()
            if tool == EMPTY_TOOL:
                continue
            try:
                step = row.build_step()
            except eng.EngineError:
                if strict:
                    raise
                continue
            if step is None:
                continue
            if strict and isinstance(step, eng.ConcatStep) and not step.files:
                raise eng.EngineError(
                    f"В строке «Склеивание №{row.index + 1}» не добавлены файлы")
            steps.append(step)
        if strict and not steps:
            raise eng.EngineError("Выберите хотя бы один инструмент")
        return steps

    def _update_run_state(self) -> None:
        # Метод вызывается и на этапе сборки интерфейса, когда кнопок ещё нет.
        if not hasattr(self, "run_btn"):
            return
        if hasattr(self, "target_var"):
            self._sync_target_extension()
        ready = bool(self.source_var.get()) and any(
            row.var.get() != EMPTY_TOOL for row in self.rows)
        state = "normal" if ready else "disabled"
        if str(self.run_btn["state"]) != state:
            self.run_btn.config(state=state)

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        try:
            source = self.source_var.get().strip()
            if not source:
                raise eng.EngineError("Выберите файл для преобразования")
            steps = self._collect_steps(strict=True)
            target = self.target_var.get().strip()
            if not target:
                self._suggest_target(source)
                target = self.target_var.get().strip()
            if os.path.abspath(target) == os.path.abspath(source):
                raise eng.EngineError("Файл результата совпадает с исходным")
        except eng.EngineError as exc:
            messagebox.showerror("Ошибка", str(exc))
            return

        self._set_busy(True)
        self.cancel_event.clear()
        self.log("=" * 68)
        self.log(f"Старт: {os.path.basename(source)} → {os.path.basename(target)}")
        self.worker = threading.Thread(target=self._worker,
                                       args=(source, steps, target),
                                       daemon=True)
        self.worker.start()

    def _worker(self, source: str, steps: list, target: str) -> None:
        try:
            eng.Pipeline(self.log, self.cancel_event.is_set).run(
                source, steps, target)
            self.log_queue.put(("done", None))
        except eng.EngineError as exc:
            self.log_queue.put(("cancel" if isinstance(exc, eng.CancelledError)
                                else "error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - показываем всё в лог
            self.log_queue.put(("error", f"Непредвиденная ошибка: {exc}"))

    def cancel(self) -> None:
        self.cancel_event.set()
        self.record_event.set()
        self.cancel_downloads()
        self.log("Отмена… дожидаюсь завершения ffmpeg")

    def _sync_progress(self) -> None:
        """Одна полоса на все задачи: крутим её, пока жив хоть один поток.

        Загрузки теперь независимы от цепочки преобразования, поэтому просто
        «stop в _set_busy» остановил бы полосу, когда остальные закачки ещё
        работают.
        """
        busy = self._active_downloads > 0 or bool(
            self.worker and self.worker.is_alive())
        if busy and not self._progress_running:
            self.progress.start(12)
            self._progress_running = True
        elif not busy and self._progress_running:
            self.progress.stop()
            self._progress_running = False

    def _set_busy(self, busy: bool) -> None:
        if busy:
            self._sync_progress()
            self.run_btn.config(state="disabled")
            self.cancel_btn.config(state="normal")
        else:
            self.cancel_btn.config(state="disabled")
            self._sync_progress()
            self._update_run_state()

    # ------------------------------------------------------------------ лог
    def log(self, message: str) -> None:
        self.log_queue.put(("line", message))

    def _drain_log(self) -> None:
        try:
            for _ in range(200):
                message = self.log_queue.get_nowait()
                kind = message[0]
                if kind == "line":
                    self._append_log(message[1])
                elif kind == "done":
                    self._set_busy(False)
                    self._append_log("✓ Преобразование завершено")
                elif kind == "cancel":
                    self._set_busy(False)
                    self._append_log("✗ Отменено")
                elif kind == "error":
                    self._set_busy(False)
                    self._append_log("✗ " + (message[1] or ""))
                    messagebox.showerror("Ошибка",
                                         message[1] or "Неизвестная ошибка")
                elif kind == "record_level":
                    if self.record_row is not None:
                        self.record_row.set_level(message[1])
                elif kind == "record_done":
                    self._finish_record()
                    self._append_log(f"✓ Запись сохранена: {message[1]}")
                    # Записанный файл сразу становится исходным: обычно его
                    # хотят обработать дальше.
                    self.source_var.set(message[1])
                    self.info_var.set("запись подставлена как исходный файл")
                    self._reset_record_row()
                    self._update_run_state()
                elif kind == "record_cancel":
                    self._finish_record()
                    self._append_log("✗ Запись отменена")
                elif kind == "record_error":
                    self._finish_record()
                    self._append_log("✗ " + (message[1] or ""))
                    messagebox.showerror("Ошибка записи",
                                         message[1] or "Неизвестная ошибка")
                elif kind == "formats":
                    row, options = message[1], message[2]
                    if row in self.download_rows:
                        row.apply_formats(options)
                elif kind == "formats_failed":
                    row, text = message[1], message[2]
                    if row in self.download_rows:
                        row.formats_failed(text or "Не удалось получить варианты")
                    self._append_log("✗ " + (text or ""))
                    messagebox.showerror("Ошибка", text or "Неизвестная ошибка")
                elif kind == "download_row":
                    row, job = message[1], message[2]
                    if row in self.download_rows:
                        row.apply_result(job)
                    self._download_finished()
                    if job.status == "done":
                        self._append_log(f"✓ Загрузка завершена: "
                                         f"{job.downloaded_path}")
                        # Первый скачанный файл становится исходным автоматически:
                        # обычно пользователь сразу хочет его обработать.
                        if not self.source_var.get().strip():
                            self.source_var.set(job.downloaded_path)
                            self.info_var.set(
                                "загружен и подставлен как исходный файл")
                            self._update_run_state()
                    else:
                        self._append_log("✗ Загрузка не удалась: "
                                         + (job.error or "ошибка"))
                        messagebox.showerror("Ошибка", job.error or "Загрузка не удалась")
        except queue.Empty:
            pass
        finally:
            self._reschedule_log_drain()

    def _reschedule_log_drain(self) -> None:
        """Планирует следующий проход цикла журнала, отменяя предыдущий.

        Без отмены прямой вызов _drain_log (например, из тестов) оставил бы
        в очереди Tcl «висячий» after-скрипт, который падает после destroy().
        """
        if not self._alive:
            return
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:  # noqa: BLE001 - ID уже мог отработать
                pass
            self._after_id = None
        try:
            self._after_id = self.after(150, self._drain_log)
        except tk.TclError:  # окно разрушено
            self._alive = False

    def _append_log(self, text: str) -> None:
        self.log_text.config(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")


def main() -> None:
    root = tk.Tk()
    root.title("FFMW - FFmpeg Media Wizard")
    root.geometry("980x760")
    root.minsize(860, 620)
    try:
        eng.check_binaries()
    except eng.EngineError as exc:
        messagebox.showerror("FFmpeg не найден", str(exc))
        root.destroy()
        return
    ui = App(root)
    ui.pack(fill="both", expand=True)
    root.protocol("WM_DELETE_WINDOW", lambda: (ui.shutdown(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
