"""Dialer: StreamingDialer — nhận kết quả hội thoại rồi dựng DialResult cho scheduler.

Luồng gọi thật đi qua API HTTP /calls của bên voicebot (xem trigger_voicebot.py / auto_trigger.py).
"""
from .streaming_dialer import StreamingDialer, StreamingDialerConfig

__all__ = ["StreamingDialer", "StreamingDialerConfig"]
