# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          __init__.py
# IDE:           PyCharm
# Description:   存储层：Elasticsearch 读写
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
from .store_class import store
from .store_utils import es_health

__all__ = ['store', 'es_health']
