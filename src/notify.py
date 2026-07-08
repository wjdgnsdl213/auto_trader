"""텔레그램 알림 (선택 기능) — .env에 토큰/챗ID가 있으면 자동 활성화.

TELEGRAM_BOT_TOKEN: @BotFather 로 봇 생성 후 발급
TELEGRAM_CHAT_ID:   봇에게 아무 메시지 보낸 뒤
                    https://api.telegram.org/bot<토큰>/getUpdates 에서 chat.id 확인
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger("notify")


class Notifier:
    def __init__(self):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN") or ""
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID") or ""

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str):
        if not self.enabled:
            return
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                data=json.dumps({"chat_id": self.chat_id, "text": text}).encode(),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # 알림 실패가 매매를 막으면 안 된다
            log.warning("텔레그램 전송 실패: %s", e)
