from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from PySide6.QtCore import QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget)

from .core import DEFAULT_MARKERS, asset_root, parse_probe, subprocess_flags


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("离线字幕工坊")
        self.resize(920, 850)
        self.setMinimumSize(760, 740)
        self.setAcceptDrops(True)
        self.video: Path | None = None
        self.output_dir: Path | None = None
        self.job_dir: Path | None = None
        self.process: QProcess | None = None
        self.kind = ""
        self.buffer = b""
        self.error = ""
        self.done: dict | None = None
        self.probe_ok = False
        self.cancelling = False
        self.close_after_cancel = False
        self.log_file = None
        self.kill_timer = QTimer(self)
        self.kill_timer.setSingleShot(True)
        self.kill_timer.timeout.connect(self.force_stop)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(30, 24, 30, 24)
        layout.setSpacing(14)
        title = QLabel("离线字幕工坊")
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel("本地转录 · 中文 / 英文 · 原文 SRT     /     OFFLINE SUBTITLES")
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)
        self.drop = QFrame()
        self.drop.setObjectName("drop")
        drop_layout = QVBoxLayout(self.drop)
        self.file_label = QLabel("将视频拖入窗口，或选择一个文件")
        self.file_label.setWordWrap(True)
        self.file_label.setAlignment(Qt.AlignCenter)
        drop_layout.addWidget(self.file_label)
        self.choose = QPushButton("选择视频…")
        self.choose.clicked.connect(self.choose_video)
        drop_layout.addWidget(self.choose, alignment=Qt.AlignCenter)
        layout.addWidget(self.drop)
        form = QFormLayout()
        form.setSpacing(12)
        self.tracks = QComboBox()
        self.tracks.addItem("请先选择视频")
        self.tracks.currentIndexChanged.connect(self.suggest_language)
        form.addRow("音轨", self.tracks)
        self.language = QComboBox()
        self.language.addItem("英语 · 生成英文 SRT", "en")
        self.language.addItem("中文 · 生成中文 SRT", "zh")
        form.addRow("原音语言", self.language)
        model_row = QHBoxLayout()
        self.model = QComboBox()
        for name, description in [("base", "4 GB 默认"), ("small", "更准、较慢"), ("medium", "建议更大显存"),
                                  ("large-v3", "建议更大显存"), ("tiny", "快速预览")]:
            exists = (asset_root() / "models" / "whisper" / f"{name}.pt").is_file()
            self.model.addItem(f"{name} · {description}" + ("" if exists else " · 未安装"), name)
        self.device = QComboBox()
        self.device.addItem("自动 · CUDA 优先", "auto")
        self.device.addItem("NVIDIA CUDA", "cuda")
        self.device.addItem("CPU", "cpu")
        model_row.addWidget(self.model, 3)
        model_row.addWidget(self.device, 2)
        form.addRow("Whisper / 计算设备", model_row)
        self.markers = QLineEdit("; ".join(DEFAULT_MARKERS))
        self.markers.setToolTip("用英文分号分隔；按字面、不区分大小写清理。清空表示不清理。")
        form.addRow("清理标记（; 分隔）", self.markers)
        output_row = QHBoxLayout()
        self.output_label = QLineEdit("默认保存至视频所在目录下的新任务文件夹")
        self.output_label.setReadOnly(True)
        self.output_button = QPushButton("选择目录…")
        self.output_button.clicked.connect(self.choose_output)
        output_row.addWidget(self.output_label)
        output_row.addWidget(self.output_button)
        form.addRow("输出位置", output_row)
        layout.addLayout(form)
        self.keep_wav = QCheckBox("处理成功后保留 WAV（16 kHz / 单声道）")
        layout.addWidget(self.keep_wav)
        note = QLabel("4 GB 显存默认使用 base；显存不足可切换 CPU。模型随便携包提供，运行时不下载。\n音轨标签可能缺失，请核对原音语言。失败或取消时保留已提取的 WAV 和日志。")
        note.setObjectName("note")
        note.setWordWrap(True)
        layout.addWidget(note)
        action_row = QHBoxLayout()
        self.start = QPushButton("生成字幕")
        self.start.setObjectName("primary")
        self.start.setEnabled(False)
        self.start.clicked.connect(self.start_job)
        self.cancel = QPushButton("取消任务")
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.cancel_job)
        self.open_output = QPushButton("打开输出目录")
        self.open_output.setEnabled(False)
        self.open_output.clicked.connect(self.reveal_output)
        action_row.addWidget(self.start, 2)
        action_row.addWidget(self.cancel)
        action_row.addWidget(self.open_output)
        layout.addLayout(action_row)
        self.status = QLabel("等待视频")
        self.progress = QProgressBar()
        self.progress.setValue(0)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1500)
        self.log.setPlaceholderText("处理记录与错误详情会显示在这里。")
        layout.addWidget(self.log, 1)
        self.controls = [self.choose, self.tracks, self.language, self.model, self.device,
                         self.markers, self.output_button, self.keep_wav]
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #111b29; color: #e5edf7; font-size: 14px; }
            QLabel#title { font-size: 28px; font-weight: 700; }
            QLabel#subtitle, QLabel#note { color: #93a8be; font-size: 12px; }
            QFrame#drop { background: #18283b; border: 1px dashed #45617b; border-radius: 10px; padding: 12px; }
            QFrame#drop QLabel { background: transparent; }
            QPushButton { background: #263b51; border: 1px solid #37536c; border-radius: 6px; padding: 9px 15px; }
            QPushButton:hover { background: #34536e; }
            QPushButton#primary { background: #58d5bc; color: #10242b; font-weight: 700; border: none; }
            QPushButton:disabled { background: #1c2a39; color: #718295; border-color: #26384b; }
            QLineEdit, QComboBox, QPlainTextEdit { background: #0d1622; border: 1px solid #31475f; border-radius: 5px; padding: 7px; }
            QComboBox QAbstractItemView { background: #18283b; selection-background-color: #34536e; }
            QProgressBar { border: none; background: #253649; border-radius: 4px; text-align: center; height: 18px; }
            QProgressBar::chunk { background: #359b89; border-radius: 4px; }
        """)

    def append_log(self, text: str):
        self.log.appendPlainText(text.rstrip())
        if self.log_file:
            self.log_file.write(text.rstrip() + "\n")
            self.log_file.flush()

    def choose_video(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择视频", "", "视频 (*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts *.m2ts *.wmv);;所有文件 (*)")
        if path:
            self.load_video(Path(path))

    def choose_output(self):
        folder = QFileDialog.getExistingDirectory(self, "选择字幕输出目录")
        if folder:
            self.output_dir = Path(folder)
            self.output_label.setText(folder)

    def suggest_language(self):
        data = self.tracks.currentData()
        if data:
            language = data.get("language", "").lower()
            if language in {"zh", "zho", "chi", "cmn", "zh-cn", "zh-tw"}:
                self.language.setCurrentIndex(1)
            elif language in {"en", "eng"}:
                self.language.setCurrentIndex(0)

    def load_video(self, path: Path):
        if self.process:
            return
        if not path.is_file():
            QMessageBox.warning(self, "无法打开", "请选择本地视频文件。")
            return
        self.video = path.resolve()
        self.file_label.setText(str(self.video))
        self.tracks.clear()
        self.start.setEnabled(False)
        self.status.setText("正在读取音轨…")
        self.log.clear()
        self.probe_ok = False
        self.launch("probe", ["--probe", str(self.video)])

    def launch(self, kind: str, args: list[str]):
        self.kind = kind
        self.error = ""
        self.done = None
        self.buffer = b""
        self.cancelling = False
        self.process = QProcess(self)
        process = self.process
        if getattr(sys, "frozen", False):
            program, arguments = str(Path(sys.executable).with_name("subtitle-worker.exe")), args
        else:
            program, arguments = sys.executable, [str(Path(__file__).resolve().parent.parent / "main.py"), *args]
        process.setProgram(program)
        process.setArguments(arguments)
        process.readyReadStandardOutput.connect(self.read_stdout)
        process.readyReadStandardError.connect(self.read_stderr)
        process.finished.connect(self.finished)
        process.errorOccurred.connect(self.process_error)
        for control in self.controls:
            control.setEnabled(False)
        self.start.setEnabled(False)
        self.cancel.setEnabled(True)
        self.progress.setRange(0, 0)
        process.start()

    def read_stdout(self):
        if not self.process:
            return
        self.buffer += bytes(self.process.readAllStandardOutput())
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                event = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self.append_log(line.decode("utf-8", errors="replace"))
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "progress" and not self.cancelling:
                stage = event["stage"]
                if stage != self.status.text():
                    self.append_log(f"{datetime.now():%H:%M:%S}  {stage}")
                self.progress.setRange(0, 100)
                self.progress.setValue(int(event["percent"]))
                self.status.setText(stage)
            elif kind == "probe":
                tracks, duration = parse_probe(event["data"])
                for track in tracks:
                    self.tracks.addItem(track.label, {"index": track.index, "language": track.language})
                self.probe_ok = bool(tracks)
                self.append_log(f"发现 {len(tracks)} 条音轨；时长：{duration:.1f} 秒" if duration else f"发现 {len(tracks)} 条音轨；时长未知")
                if not tracks:
                    self.error = "该文件没有可读取的音轨。"
            elif kind == "error":
                self.error = event["message"]
                self.append_log("错误：" + self.error)
            elif kind == "done":
                self.done = event
                self.cancel.setEnabled(False)
            elif kind == "cancelled":
                self.cancelling = True

    def read_stderr(self):
        if self.process:
            text = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace")
            if text.strip():
                self.append_log(text)

    def start_job(self):
        if self.process or not self.video or not self.tracks.currentData():
            return
        model = self.model.currentData()
        if not (asset_root() / "models" / "whisper" / f"{model}.pt").is_file():
            QMessageBox.warning(self, "缺少模型", f"请在联网准备阶段安装 {model} 模型，或选择已安装的模型。")
            return
        try:
            root = self.output_dir or self.video.parent
            self.job_dir = Path(tempfile.mkdtemp(prefix=f"subtitles-{datetime.now():%Y%m%d-%H%M%S}-", dir=root))
            config = {"video": str(self.video), "output_dir": str(self.job_dir),
                      "track": self.tracks.currentData()["index"], "language": self.language.currentData(),
                      "model": model, "device": self.device.currentData(),
                      "markers": self.markers.text().split(";"), "keep_wav": self.keep_wav.isChecked()}
            config_path = self.job_dir / "job.json"
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            self.log_file = (self.job_dir / "run.log").open("a", encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "无法写入输出目录", str(exc))
            return
        self.log.clear()
        self.append_log(f"任务目录：{self.job_dir}")
        self.append_log(f"Whisper {model} / {config['device']} / {config['language']}")
        self.open_output.setEnabled(True)
        self.launch("worker", ["--worker", str(config_path)])

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.error = "无法启动处理进程：" + self.process.errorString()
            self.append_log(self.error)
            self.finished(-1, QProcess.CrashExit)

    def finished(self, code, exit_status):
        self.kill_timer.stop()
        self.read_stdout()
        self.read_stderr()
        process, self.process = self.process, None
        if process:
            process.deleteLater()
        self.progress.setRange(0, 100)
        if self.done and code == 0:
            self.progress.setValue(100)
            self.status.setText(f"已完成 · {self.done['segments']} 条字幕")
            self.append_log("字幕已保存：" + self.done["output"])
            for warning in self.done.get("warnings", []):
                self.append_log(warning)
        elif self.cancelling:
            self.progress.setValue(0)
            self.status.setText("任务已取消")
            self.append_log("任务已取消；已提取的 WAV 和日志留在任务目录。")
        elif code != 0 or self.error or (self.kind == "worker" and not self.done):
            self.progress.setValue(0)
            self.status.setText("处理失败 · 请查看下方日志")
            if not self.error:
                self.append_log(f"处理进程异常结束（退出码 {code}）。")
        else:
            self.progress.setValue(0)
            self.status.setText("音轨已读取 · 核对语言后即可生成")
        if self.log_file:
            self.log_file.close()
            self.log_file = None
        for control in self.controls:
            control.setEnabled(True)
        self.start.setEnabled(self.probe_ok)
        self.cancel.setEnabled(False)
        if self.close_after_cancel:
            self.close()

    def cancel_job(self):
        if self.process and not self.cancelling:
            self.cancelling = True
            self.status.setText("正在取消…")
            self.cancel.setEnabled(False)
            self.process.write(b"cancel\n")
            self.kill_timer.start(5000)

    def force_stop(self):
        if not self.process or self.process.state() == QProcess.NotRunning:
            return
        pid = int(self.process.processId())
        if pid <= 0:
            return
        if sys.platform == "win32":
            # Kill the whole tree so ffmpeg cannot continue writing after cancellation.
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               timeout=10, **subprocess_flags())
            except (OSError, subprocess.TimeoutExpired) as exc:
                self.append_log(f"终止子进程树失败：{exc}")
        else:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.process.kill()

    def reveal_output(self):
        if self.job_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.job_dir)))

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.process and len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self.process and len(urls) == 1 and urls[0].isLocalFile():
            self.load_video(Path(urls[0].toLocalFile()))
            event.acceptProposedAction()

    def closeEvent(self, event):
        if self.process:
            reply = QMessageBox.question(self, "任务仍在运行", "取消当前任务并关闭？",
                                         QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply == QMessageBox.Yes:
                self.close_after_cancel = True
                self.cancel_job()
            event.ignore()
        else:
            event.accept()


def run() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("离线字幕工坊")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    window = Window()
    window.show()
    if "--gui-smoke" in sys.argv:
        index = sys.argv.index("--gui-smoke")
        def finish_smoke():
            ok = window.grab().save(sys.argv[index + 1])
            app.exit(0 if ok else 1)
        QTimer.singleShot(1000, finish_smoke)
    return app.exec()
