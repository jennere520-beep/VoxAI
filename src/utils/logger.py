"""应用日志模块"""
import logging
import sys
from datetime import datetime

from utils.paths import get_project_root


def setup_logger(name: str = "voice_input", level: int = logging.INFO) -> logging.Logger:
    """配置并返回日志器"""
    logger = logging.getLogger(name)
    logger.setLevel(level)

    # 避免重复添加 handler
    if logger.handlers:
        return logger

    # 日志目录（源码运行=项目根目录，打包后=exe 所在目录）
    log_dir = get_project_root() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    # 文件 handler（按天轮转）
    log_file = log_dir / f"{datetime.now().strftime('%Y-%m-%d')}.log"
    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_handler.setLevel(level)

    # 控制台 handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)

    # 格式
    formatter = logging.Formatter(
        '[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s',
        datefmt='%H:%M:%S'
    )
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger
