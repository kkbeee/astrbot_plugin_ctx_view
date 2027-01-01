"""模型账本的官方价格目录：Schema、目录存取、匹配、同步与厂商适配器。

这里的模块都只依赖标准库。``catalog`` 负责本地目录文件（内置快照 + 插件数据目录），
``matcher`` 负责「请求名 → 计费模型」的匹配，``sync`` 负责抓取、解析、比对与候选变更，
``adapters`` 里是各类官方定价页的解析器。
"""

from . import catalog, matcher, schema  # noqa: F401

__all__ = ["catalog", "matcher", "schema"]
