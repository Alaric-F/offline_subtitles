# Windows C++ 主程序

构建、组件目录和工作进程协议见 [NATIVE_DEVELOP.md](../../NATIVE_DEVELOP.md)。

主程序提供浅色界面、异步任务、进度与耗时、覆盖确认和独立日志。`--gui-smoke OUTPUT.bmp` 保存真实窗口截图；`--layout-smoke REPORT.json` 检查不同窗口大小和模拟 DPI 下的控件布局。两者均不替代真实模型推理测试。

进程、取消、模型协议、文件校验和日志权限回归已接入 CTest。Qwen 工作进程与主界面隔离，退出或崩溃后仍可继续操作界面。
