from __future__ import annotations

import pytest
import requests

from tests.shared.runtime_data import (
    find_by_id,
    load_json,
    read_reading_progress,
)
from tests.shared.test_constants import PRIMARY_COMIC_ID


@pytest.mark.integration
def test_save_progress_updates_filesystem_and_response(integration_runtime):
    """
    用例描述:
    - 用例目的: 验证漫画阅读进度只写入独立进度库，不改写主 JSON 或写前备份。
    - 测试步骤:
      1. 读取 comics_database.json，确认初始 current_page，并记录主文件与写前备份状态。
      2. 调用 PUT /api/v1/comic/progress 更新进度。
      3. 校验 HTTP 响应、主 JSON 未变化、独立 SQLite 记录已更新。
      4. 再次读取详情接口，确认读到新的有效页码。
    - 预期结果:
      1. 接口返回 200 且业务 code=200。
      2. 响应体 current_page 与请求值一致。
      3. 主 JSON 哈希、修改时间及写前备份均保持不变。
      4. 详情接口返回新的 current_page。
    - 历史变更:
      - 2026-03-23: 初始创建并纳入门禁。
      - 2026-03-23: 补充统一用例描述模板并复用共享 JSON 工具。
      - 2026-12-16: 进度迁移到 reading_progress.db，断言改为校验 SQLite 与主库零写入。
    """
    base_url = integration_runtime["base_url"]
    meta_dir = integration_runtime["meta_dir"]
    comics_path = meta_dir / "comics_database.json"
    pre_write_backup = meta_dir / "comics_database.json.bkp"

    comics_before = load_json(comics_path).get("comics", [])
    detail_before = find_by_id(comics_before, PRIMARY_COMIC_ID)

    assert detail_before is not None
    assert detail_before["current_page"] == 1

    before_bytes = comics_path.read_bytes()
    before_mtime_ns = comics_path.stat().st_mtime_ns
    backup_before = pre_write_backup.read_bytes() if pre_write_backup.exists() else None

    response = requests.put(
        f"{base_url}/api/v1/comic/progress",
        json={"comic_id": PRIMARY_COMIC_ID, "current_page": 2},
        timeout=5,
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["code"] == 200
    assert payload["data"]["comic_id"] == PRIMARY_COMIC_ID
    assert payload["data"]["current_page"] == 2

    assert comics_path.read_bytes() == before_bytes
    assert comics_path.stat().st_mtime_ns == before_mtime_ns
    assert (pre_write_backup.read_bytes() if pre_write_backup.exists() else None) == backup_before

    stored = read_reading_progress(meta_dir, "local", PRIMARY_COMIC_ID)
    assert stored is not None
    assert stored["current_page"] == 2
    assert stored["last_read_time"]

    detail_response = requests.get(
        f"{base_url}/api/v1/comic/detail",
        params={"comic_id": PRIMARY_COMIC_ID, "include_chapters": "false"},
        timeout=5,
    )
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["code"] == 200
    assert detail_payload["data"]["current_page"] == 2

    # 详情接口会按既有逻辑修复本地封面路径；该测试只关注进度，不能把共享
    # 种子数据的封面变化留给后续用例。
    current_cover = (find_by_id(load_json(comics_path).get("comics", []), PRIMARY_COMIC_ID) or {}).get("cover_path")
    if current_cover != detail_before.get("cover_path"):
        requests.put(
            f"{base_url}/api/v1/comic/edit",
            json={"comic_id": PRIMARY_COMIC_ID, "cover_path": detail_before.get("cover_path")},
            timeout=5,
        )
