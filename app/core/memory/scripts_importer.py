"""
scripts_importer.py - 动态加载 .agents 目录下的维护脚本
"""

import importlib.util
from pathlib import Path


def get_consolidator():
    """获取 MemoryConsolidator 实例"""
    root = Path(__file__).resolve().parents[3]
    script_path = root / ".agents" / "skills" / "memory-keeper" / "scripts" / "consolidate.py"
    
    spec = importlib.util.spec_from_file_location("consolidate_module", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法定位 consolidate.py: {script_path}")
    
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.MemoryConsolidator(workspace_root=root)
