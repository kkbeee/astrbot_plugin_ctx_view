"""模型身份与渠道识别（纯标准库）。

AstrBot 的请求表只记 ``provider_id``（例如 ``deepseek/deepseek-flash``）与
``provider_model``；渠道是不是官方 API，要看 ``cmd_config.json`` 里这个提供商
（或它的 provider source）的 ``api_base`` 主机名。主机名命中 ``sources.json``
的 ``official_hosts``，才认为请求走的是官方渠道，才允许自动套用官方价。

第三方中转、自建反代、本地部署的同名模型主机名对不上，只会得到
``third_party_reference``（官方价仅供参考），不会静默套价。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

CONFIG_FILENAME = "cmd_config.json"


@dataclass(frozen=True)
class Channel:
    """一次请求的渠道身份。"""

    provider_id: str
    source_id: str
    host: str
    vendor: str | None
    known: bool
    official: bool
    note: str = ""


class ChannelResolver:
    """按 AstrBot 配置把 provider_id 解析成「哪家厂商的官方渠道 / 第三方渠道」。"""

    def __init__(self, config_path: str | Path | None, sources: list[dict] | None = None):
        self._source_hosts: dict[str, str] = {}
        self._provider_sources: dict[str, str] = {}
        self._host_rules: list[tuple[str, str]] = []
        for source in sources or []:
            vendor = str(source.get("provider") or "").strip().lower()
            if not vendor:
                continue
            for host in source.get("official_hosts") or []:
                clean = str(host or "").strip().lower().lstrip(".")
                if clean:
                    self._host_rules.append((clean, vendor))
        self._config_ok = False
        self.config_path = Path(config_path) if config_path else None
        if self.config_path is not None:
            self._load()

    def _load(self) -> None:
        try:
            with open(self.config_path, encoding="utf-8-sig") as handle:  # type: ignore[union-attr]
                config = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(config, dict):
            return
        self._config_ok = True
        for source in config.get("provider_sources") or []:
            if not isinstance(source, dict):
                continue
            source_id = str(source.get("id") or "").strip()
            host = _host_of(source.get("api_base") or source.get("base_url"))
            if source_id and host:
                self._source_hosts[source_id] = host
        for provider in config.get("provider") or []:
            if not isinstance(provider, dict):
                continue
            provider_id = str(provider.get("id") or "").strip()
            source_id = str(provider.get("provider_source_id") or "").strip()
            if provider_id and source_id:
                self._provider_sources[provider_id] = source_id

    # -------------------------------------------------------------- 查询
    def vendor_for_host(self, host: str) -> str | None:
        clean = str(host or "").strip().lower()
        if not clean:
            return None
        for rule, vendor in self._host_rules:
            if clean == rule or clean.endswith("." + rule):
                return vendor
        return None

    def source_for(self, provider_id: str) -> tuple[str, str]:
        """返回 (provider_source_id, host)；找不到就是 ("", "")。"""
        provider_id = str(provider_id or "").strip()
        if not provider_id:
            return "", ""
        source_id = self._provider_sources.get(provider_id)
        if not source_id:
            source_id = self._provider_sources.get(provider_id.lower())
        if not source_id and "/" in provider_id:
            source_id = provider_id.split("/", 1)[0]
        host = self._source_hosts.get(source_id, "")
        return source_id, host

    def resolve(self, provider_id: str) -> Channel:
        provider_id = str(provider_id or "").strip()
        source_id, host = self.source_for(provider_id)
        if not provider_id:
            return Channel("", "", "", None, False, False, "请求没有记录 provider_id")
        if not host:
            return Channel(
                provider_id,
                source_id,
                "",
                None,
                False,
                False,
                "AstrBot 配置里找不到这个提供商的 api_base，无法确认渠道",
            )
        vendor = self.vendor_for_host(host)
        if vendor:
            return Channel(
                provider_id,
                source_id,
                host,
                vendor,
                True,
                True,
                f"渠道主机 {host} 是 {vendor} 官方 API",
            )
        return Channel(
            provider_id,
            source_id,
            host,
            None,
            True,
            False,
            f"渠道主机 {host} 不是已知的官方 API（第三方或自建）",
        )

    def official_hosts(self) -> list[tuple[str, str]]:
        return list(self._host_rules)

    def config_ok(self) -> bool:
        return self._config_ok


def _host_of(url: object) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        return (urlparse(text).hostname or "").lower()
    except ValueError:
        return ""
