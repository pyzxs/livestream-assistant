# -*- coding: UTF-8 -*-
"""本地数据仓库包：按业务域拆分，统一从此处导出。"""
from __future__ import annotations

from src.core.db._core import *  # noqa: F401,F403
from src.core.db._core import _lock, _local, _registry, _generation, _schema_gen, _path_override, _unavailable, _writer, _key, _drop, _migrate_config_sections, _BatchWriter, _meta_get, _meta_set  # noqa: F401
from src.core.db.library import *  # noqa: F401,F403
from src.core.db.keywords import *  # noqa: F401,F403
from src.core.db.keywords import _keyword_dict  # noqa: F401
from src.core.db.products import *  # noqa: F401,F403
from src.core.db.products import _product_dict  # noqa: F401
from src.core.db.scripts import *  # noqa: F401,F403
from src.core.db.scripts import _script_record_dict  # noqa: F401
from src.core.db.gifts import *  # noqa: F401,F403
from src.core.db.gifts import _GIFT_RULE_COLUMNS, _GIFT_RULE_WRITE_COLUMNS  # noqa: F401
from src.core.db.events import *  # noqa: F401,F403
from src.core.db.events import _DAILY_BROADCAST_SQL, _DAILY_EVENT_SQL, _FAN_EVENT_SQL, _RAW_EVENT_JSON, _SESSION_SELECT, _daily_sql, _day_start, _fan_upsert_sql, _rebuild_daily, _session_id, _session_row  # noqa: F401
from src.core.db.fans import *  # noqa: F401,F403
from src.core.db.fans import _FAN_SELECT, _fan_note_lookup, _fan_row, _tags_text, _top_fans_query, _top_gifts_query  # noqa: F401
from src.core.db.reports import *  # noqa: F401,F403
from src.core.db.migrate import *  # noqa: F401,F403
from src.core.db.migrate import _quarantine, _read_config_files_payload, _strip_txt  # noqa: F401
from src.core.db.backup import *  # noqa: F401,F403
