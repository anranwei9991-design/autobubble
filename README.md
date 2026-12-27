# 创园孔位装配助手

一个可离线运行的 Windows 桌面工具，用于从 CAD 板件图纸或 SOLIDWORKS 装配体中识别孔位、匹配标准件，并在核对后将选中的配件添加到装配体。

## 功能

- **CAD 孔位识别**：导入 DXF 或 DWG，分割板件轮廓，按已学习的孔型匹配配件，导出 BOM。
- **三维装配工作台**：扫描已打开的 SOLIDWORKS 装配体，在孔位清单或三维机架上查看待添加、已装、保留及待核对的孔位。
- **孔位记忆库**：在 SolidWorks 中选取已装好的样件与对应板面，通过「记住新样件」保存孔型规则，供后续图纸或装配复用。

- **本地配件库**：选择标准件目录，按型号和类别浏览本地模型，可打开模型或插入当前装配体。

## 运行环境

- Windows 10 或 11（x64）、Python 3.13 和 Microsoft Edge WebView2 Runtime。
- 读取二维 DXF 可直接使用。DWG 与包含三维实体的图纸需要本机 AutoCAD Core Console（accoreconsole.exe）。安装在其他目录时，请将其所在目录加入 PATH。
- 实时扫描、定位和添加配件需要本机安装并启动 SOLIDWORKS。建议先用装配体副本试用，确认孔位和朝向后再执行添加。
- 工具首次启动使用空孔型库。实际模型和标准配件由使用者在本机提供。

## 从源码启动

在仓库根目录打开 PowerShell：

    py -3.13 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe desk.py

程序把孔位记忆保存在 %LOCALAPPDATA%\Chuangyuan\HoleAssistant。可设置环境变量 CHUANGYUAN_HOLE_DATA_DIR，把试用和日常使用分开：

    $env:CHUANGYUAN_HOLE_DATA_DIR = Join-Path $env:TEMP 'ChuangyuanHoleAssistantDemo'
    .\.venv\Scripts\python.exe desk.py

生成一张只包含两个虚构板件的二维示例图：

    .\.venv\Scripts\python.exe examples\make_demo_dxf.py
    .\.venv\Scripts\python.exe desk.py

在「CAD 孔位识别」中导入生成的 demo-plates.dxf，切到「全部板」查看识别的板件。要匹配配件，可以用自己的配件模型在 SOLIDWORKS 中建立孔型规则。

## 构建 Windows 程序

    .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
    .\Build.ps1 -Python .\.venv\Scripts\python.exe

生成的应用位于 dist\HoleAssistant。启动时保留同目录下的 _internal 文件夹。

构建脚本从本机 SOLIDWORKS 安装中查找 COM 互操作程序集。也可通过 -SolidWorksInterop 指定 SolidWorks.Interop.sldworks.dll 的完整路径。-SkipSolidWorksHelper 可用于构建二维 DXF 试用版。源码运行时如需使用配件打包和导轨生成，请先执行 .\Build.ps1 -HelperOnly。

标准件分发、注册规则或管理目录可能会写入本地工作数据。原始图纸读取和板件识别只需要副本。软件依赖的 SOLIDWORKS、AutoCAD 和 WebView2 适用各自的许可。

## 许可证

项目源码采用 MIT 许可证，见 LICENSE。
