"""在收集测试模块之前隔离默认配置和日志，包括 app.main 的模块级实例。"""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def pytest_configure(config: pytest.Config) -> None:
    from app import config as app_config

    # 临时目录覆盖整个会话；显式传入 tmp_path 的测试仍可独立模拟迁移、换址。
    directory = TemporaryDirectory(prefix="tactrans-pytest-", ignore_cleanup_errors=True)
    config.add_cleanup(directory.cleanup)
    patch = pytest.MonkeyPatch()
    patch.setattr(app_config, "DATA_DIR", Path(directory.name))
    patch.setattr(app_config, "CONFIG_PATH", Path(directory.name) / "config.json")
    config.add_cleanup(patch.undo)

    def close_test_log() -> None:
        # 只关闭已由测试加载的文件句柄，便于 Windows 回收整个临时目录。
        main = sys.modules.get("app.main")
        if main is not None:
            main.app_logger.close()

    config.add_cleanup(close_test_log)
