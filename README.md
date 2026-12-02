# 《圣杯骑士》简体中文汉化工程

玩家可在 [GitHub Releases](https://github.com/zfyu222/knights-of-the-chalice-hanhua/releases/) 下载汉化补丁和查看安装说明。工程针对 Windows Steam Build 4198045。

## 译文与映射

| 内容 | 简体中文译文 | 源资源映射 |
| --- | --- | --- |
| 对话、说明、帮助和界面 | [正文译文](knights-of-the-chalice_text_translated.csv) | [正文映射](knights-of-the-chalice_text.mapping.json) |
| 帮助链接与补充界面标签 | [附加译文](knights-of-the-chalice_help_links_text_translated.csv) | [附加映射](knights-of-the-chalice_help_links_text.mapping.json) |
| 标题、地图和结束画面 | [图片译文](knights-of-the-chalice_images_text_translated.csv) | [坐标映射](knights-of-the-chalice_images_text.mapping.json) |

## 重建文字补丁

准备自己的 Steam 原版游戏，保持 `KOTC.exe` 与脚本资源为原始版本。在工程根目录创建指向它的 `Game` 目录联接。需要 Python 3.12、Pillow 和 Noto Sans SC 可变字体。

```powershell
python extract_text.py
python extract_help_links.py
python build_text_patch.py --translation knights-of-the-chalice_text_translated.csv --help-link-translation knights-of-the-chalice_help_links_text_translated.csv --font NotoSansSC-variable.ttf --output Build/Text
```

[构建脚本](build_text_patch.py) 核对原版文件和原文哈希，生成改写脚本、运行时查找表和中文字形图集。[引擎接入源码](NativePatch/kotc_text.cpp) 经由 WinMM 代理接入 32 位渲染器。[本机编译入口](NativePatch/build.cmd) 需要 Visual Studio 的 x86 C++ 工具链，以及 StaticHanHua 工作区布局中的 `Tools/native/MinHook` 源码和 `Tools/AINiee/venv` Python 环境。独立克隆可在编译脚本中将两处路径指向本机依赖。编译完成后可用 [文字回填脚本](install_text.py) 将载荷安装到隔离版游戏目录。

[图片安装映射](ImagePatch/INSTALL_MANIFEST.json) 记录图像目标路径和输入图像哈希。图片编辑所需的分层预览和贴图源文件为本地工作资料，独立克隆可重建文字和运行时部分。供玩家使用的完整图片载荷随 Releases 附件分发。
