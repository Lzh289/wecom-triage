"""wecom_triage —— 企业微信未读消息识别与优先级概览。

设计原则：
1. 只读：不发送、不操控 UI，只读取本地数据库。
2. 本地：不调用任何云端接口，消息内容不出本机。
3. 可解释：重要性完全由用户定义的规则算出，每一条分数都能给出理由链。
4. 确定性：相同输入必然得到相同输出，因此改配置可以立即重算并对比。

和「个人微信」版本的区别：企业微信用 wxSQLite3 AES-128 加密、
消息正文是 protobuf 包装，所以读取前需要先解密（见 README）。
"""

__version__ = "1.3.0"

import sys as _sys


def _make_console_safe() -> None:
    """让控制台输出不会因为编码问题直接崩掉（Windows 默认代码页可能是 cp1252）。"""
    for stream in (_sys.stdout, _sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


_make_console_safe()
