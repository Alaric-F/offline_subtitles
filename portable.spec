# Build on Windows x64. Assets are copied next to executables after collection.
from PyInstaller.utils.hooks import collect_all, copy_metadata

datas, binaries, hiddenimports = [], [], []
for package in ['whisper', 'tiktoken']:
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h
for dist in ['openai-whisper', 'torch', 'tqdm', 'regex', 'numpy', 'tiktoken']:
    datas += copy_metadata(dist)
hiddenimports += ['tiktoken_ext.openai_public', 'subtitle_app.worker', 'subtitle_app.gui']
a = Analysis(['main.py'], pathex=[SPECPATH], binaries=binaries, datas=datas,
             hiddenimports=hiddenimports, excludes=['matplotlib', 'IPython', 'pytest',
             'tensorflow', 'jax', 'torchvision', 'torchaudio', 'transformers'], noarchive=False)
pyz = PYZ(a.pure)
gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name='OfflineSubtitles',
          debug=False, strip=False, upx=False, console=False)
worker = EXE(pyz, a.scripts, [], exclude_binaries=True, name='subtitle-worker',
             debug=False, strip=False, upx=False, console=True)
coll = COLLECT(gui, worker, a.binaries, a.datas, strip=False, upx=False, name='OfflineSubtitles')
