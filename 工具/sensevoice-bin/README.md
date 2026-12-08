# SenseVoice.cpp 程序(中文快速转写用)

工作台设置里选「中文快速转写」时用(见 `工具/sensevoice.py`)。单个可执行文件,静态链接,不依赖别的库。

- 源码:[lovemefan/SenseVoice.cpp](https://github.com/lovemefan/SenseVoice.cpp)(MIT,见 `LICENSE-SenseVoice.cpp.txt`),提交 `6503f51c2357034e1443c86dabeb24ad026c4b45`
- 编译参数:`-DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF`
  - `windows-x64/sense-voice-main.exe`:本仓库 GitHub Actions 编译(`ci/sensevoice-build` 分支的 `.github/workflows/sensevoice-build.yml`),
    另加 `-DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON`、静态 C 运行库(不用装 VC++ 运行库),只用 CPU
  - `macos-arm64/sense-voice-main`:同一提交在本机编译(GitHub 的 macOS 机器当时排不上),另加
    `-DGGML_METAL_EMBED_LIBRARY=ON -DCMAKE_OSX_DEPLOYMENT_TARGET=12.0`,用 Metal(GPU)
- 模型 `sense-voice-small-q8_0.gguf` 不放这里,第一次用时下载到 whisper 模型同一个目录

SHA-256:
- windows-x64/sense-voice-main.exe `14e9fa4b5cc27fb1ab5b24bb82f04d18fae28848c6f01185f481245abeed5c04`
- macos-arm64/sense-voice-main `4356bf9b1c00cc60e817e5a02975ae9a2bbdcdd1798da8399958ff394e81c17c`
