from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

datas, binaries, hiddenimports = [], [], []
hiddenimports += ['six']  # Imported inside nagisa_utils' compiled extension.
for package in ['nagisa', 'librosa', 'soundfile']:
    data, binary, imports = collect_all(package)
    datas += data
    binaries += binary
    hiddenimports += imports
datas += collect_data_files('qwen_asr')
# Transformers 4.57 discovers lazy exports by inspecting Python source paths.
# Keep its sources on disk instead of presenting nonexistent PYZ .pyc paths.
datas += collect_data_files('transformers', include_py_files=True)
hiddenimports += collect_submodules('qwen_asr', filter=lambda name: '.cli' not in name and '.vllm_backend' not in name)
for package in ['transformers.models.qwen2', 'transformers.models.whisper']:
    hiddenimports += collect_submodules(package)
for distribution in ['qwen-asr', 'torch', 'transformers', 'accelerate', 'numpy', 'nagisa', 'dynet38', 'librosa', 'soundfile', 'safetensors', 'tokenizers', 'huggingface-hub', 'regex', 'tqdm']:
    datas += copy_metadata(distribution)
analysis = Analysis(
    ['main_worker.py'], pathex=[SPECPATH], binaries=binaries, datas=datas,
    hiddenimports=hiddenimports,
    excludes=['subtitle_app.gui', 'whisper', 'tiktoken',
              'PySide6', 'shiboken6', 'PyQt5', 'PyQt6', 'matplotlib', 'IPython', 'pytest',
              'tensorflow', 'jax', 'torchvision', 'torchaudio', 'vllm', 'gradio', 'flask',
              'qwen_asr.cli', 'qwen_asr.core.vllm_backend'],
    noarchive=False,
    module_collection_mode={'transformers': 'py'},
)
archive = PYZ(analysis.pure)
worker = EXE(archive, analysis.scripts, [], exclude_binaries=True, name='subtitle-worker',
             debug=False, strip=False, upx=False, console=True)
bundle = COLLECT(worker, analysis.binaries, analysis.datas, strip=False, upx=False, name='subtitle-worker')
