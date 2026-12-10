# Parakeet 英文快速转写程序(sherpa-onnx)

工作台「设置 → 转写方式 → 快速转写」里,视频语言选「英文」的任务用它(见 `工具/parakeet.py`)。只有 Windows 用:
Apple 芯片的 Mac 上 whisper 用 GPU 转英文比它用 CPU 还快。

- 程序:[k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) v2.0.4 官方发布的
  `sherpa-onnx-v2.0.4-win-x64-static-MT-Release-no-tts.tar.bz2` 里的 `bin/sherpa-onnx-vad-with-offline-asr.exe`,原样取出,没改。
  静态链接(含 C 运行库),不依赖其它 DLL。Apache-2.0,许可证见 `LICENSE-sherpa-onnx.txt`。
  - SHA-256 `dfd22685b1b01dcffcf9d5847cdd0c9ceed5558f5666f52a04ee12f4dfe8b71d`
- 模型(首次使用时下载到 whisper 模型目录下的 `parakeet-tdt-0.6b-v2-int8/`,连不上 huggingface.co 时换国内镜像):
  [csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8),
  由 NVIDIA [parakeet-tdt-0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2)(CC-BY-4.0)转换;VAD 用
  [csukuangfj/vad](https://huggingface.co/csukuangfj/vad) 的 `silero_vad.onnx`。
- 实测(2026-12,GitHub Actions windows-latest,4 核 CPU):10 分钟英文 Parakeet 80 秒,whisper large-v3-turbo 954 秒(约 12 倍)。
  测速工作流在 `ci/parakeet-bench` 分支。
