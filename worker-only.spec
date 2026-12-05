# Freeze the backend once. The C++ host is built separately and has no Qt runtime.
from PyInstaller.utils.hooks import collect_all, copy_metadata

datas, binaries, hiddenimports = [], [], []
for package in ["whisper", "tiktoken"]:
    package_data, package_binaries, package_imports = collect_all(package)
    datas += package_data
    binaries += package_binaries
    hiddenimports += package_imports
for distribution in ["openai-whisper", "torch", "tqdm", "regex", "numpy", "tiktoken"]:
    datas += copy_metadata(distribution)
hiddenimports += ["tiktoken_ext.openai_public", "subtitle_app.worker"]
analysis = Analysis(
    ["main_worker.py"], pathex=[SPECPATH], binaries=binaries, datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        "subtitle_app.gui", "PySide6", "shiboken6", "PyQt5", "PyQt6",
        "matplotlib", "IPython", "pytest", "tensorflow", "jax",
        "torchvision", "torchaudio", "transformers",
    ],
    noarchive=False,
)
archive = PYZ(analysis.pure)
worker = EXE(
    archive, analysis.scripts, [], exclude_binaries=True, name="subtitle-worker",
    debug=False, strip=False, upx=False, console=True,
)
bundle = COLLECT(
    worker, analysis.binaries, analysis.datas,
    strip=False, upx=False, name="subtitle-worker",
)
