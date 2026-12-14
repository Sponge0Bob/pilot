"""
fs_tools.py - 文件系统与物理测试资产探查工具 (给智能体使用的 LangChain Tool)
"""
import os
from pathlib import Path
from langchain_core.tools import tool


@tool
def check_filesystem_path(path_str: str) -> str:
    """
    探查服务器宿主机上的物理文件或目录是否存在，并检查读取权限与文件大小。
    当需要确认任务书中声明的测试输入数据（如 JSON、CSV、SQL 等数据文件或脚本）是否真实可用时，调用此工具。
    参数:
        path_str: 文件或目录的路径（绝对路径或相对路径）
    返回:
        探查报告字符串（包含存在性、权限、文件大小及状态说明）
    """
    if not path_str or not path_str.strip():
        return "【物理探查结果】路径参数为空，无需检查。"

    cleaned = path_str.strip().strip("`").strip()

    # 动态测试输出目录与相对构建产物豁免
    dynamic_prefixes = ("test_run_dir", "test_out", "build", "dist", "output", "out")
    if any(cleaned.rstrip("/").split("/")[-1].startswith(prefix) for prefix in dynamic_prefixes):
        return f"【物理探查结果: 动态测试目录】路径 [{cleaned}] 为测试运行期动态创建的隔离/输出目录，测试执行阶段会按需创建，不属于必须预置的前置输入资产。"

    p = Path(cleaned)

    # 1. 存在性检查
    if not p.exists():
        return f"【物理探查结果: 不存在】指定路径 [{cleaned}] 在宿主机绝对路径中不存在。注意：如果该文件是 Git 仓库自带的代码或测试样本（如 tests/fixtures/sample.json、examples/demo.txt 等），请调用 list_repository_tree 核对仓库目录树，仓库内自带的文件随 clone 即就绪，无需在宿主机额外上传！"

    # 2. 权限检查
    readable = os.access(p, os.R_OK)
    if not readable:
        return f"【物理探查结果: 权限受限】指定路径 [{cleaned}] 存在，但当前进程执行用户无权读取 (os.R_OK 为 False)。需提醒用户调整文件读取权限 (chmod)。"

    # 3. 文件/目录属性
    if p.is_dir():
        try:
            sub_count = len(list(p.iterdir()))
            return f"【物理探查结果: 目录有效】路径 [{cleaned}] 为有效目录，当前包含 {sub_count} 个子项目，具有读取权限。"
        except Exception as e:
            return f"【物理探查结果: 目录异常】路径 [{cleaned}] 为目录，但遍历子项目异常: {str(e)}"
    elif p.is_file():
        size = p.stat().st_size
        if size == 0:
            return f"【物理探查结果: 空文件警告】文件 [{cleaned}] 存在且可读，但大小为 0 字节 (空文件)。作为测试数据可能无效，建议提示用户提供有效测试样本。"
        else:
            size_mb = size / (1024 * 1024)
            size_desc = f"{size_mb:.2f} MB" if size_mb >= 1.0 else f"{size} 字节"
            return f"【物理探查结果: 文件正常】文件 [{cleaned}] 存在且可正常读取，大小为 {size_desc}。"
    else:
        return f"【物理探查结果: 特殊文件】路径 [{cleaned}] 存在，但为特殊设备/管道文件。"
