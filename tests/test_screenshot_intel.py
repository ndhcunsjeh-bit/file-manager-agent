"""v1.3.0 智能截图管理验收。

覆盖：语义命名、多标签、OCR、实体、视觉特征、自然语言检索、时间线、自动分组、
精确/近似重复、连拍滚动合并、保留最佳版本、时效性清理、隔离区按批次恢复、
人工纠正反馈学习与后台实时管理。全部离线运行：视觉模型用假适配器，OCR 用假引擎，
不联网、不触碰真实用户目录。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from file_manager.capabilities.screenshot_ai import parse_screenshot_query
from file_manager.core.schemas import ModelReply


# ---------------------------------------------------------------------------
# 测试替身与图片生成
# ---------------------------------------------------------------------------


class FakeVision:
    class _Config:
        model_name = "fake-vision"

    def __init__(self, payload: dict):
        self.payload = payload
        self.config = self._Config()
        self.calls = 0

    def complete(self, messages, tools, *, timeout_seconds, tool_choice="auto"):
        del messages, tools, timeout_seconds, tool_choice
        self.calls += 1
        return ModelReply(content=json.dumps(self.payload, ensure_ascii=False), tool_calls=[], raw_finish_reason="stop", usage={})

    def close(self) -> None:
        pass


class FakeOcr:
    name = "fake-ocr"

    def __init__(self, text: str):
        self.text = text

    def available(self) -> bool:
        return True

    def read_text(self, path) -> str:
        del path
        return self.text


def payload(
    *,
    theme: str = "其他",
    title: str = "截图",
    text: str = "",
    semantic_name: str = "",
    tags: list[str] | None = None,
    entities: list[dict] | None = None,
    scene: str = "",
    project: str = "",
    summary: str = "",
    visual: dict | None = None,
    ephemeral: dict | None = None,
) -> dict:
    data: dict = {"theme": theme, "title": title, "text": text}
    if semantic_name:
        data["semantic_name"] = semantic_name
    if tags is not None:
        data["tags"] = tags
    if entities is not None:
        data["entities"] = entities
    if scene:
        data["scene"] = scene
    if project:
        data["project"] = project
    if summary:
        data["summary"] = summary
    if visual is not None:
        data["visual"] = visual
    if ephemeral is not None:
        data["ephemeral"] = ephemeral
    return data


def gradient_image(size: tuple[int, int], seed: int = 0) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size)
    pixels = []
    for y in range(height):
        for x in range(width):
            pixels.append(
                (
                    (x * 5 + y * 3 + seed) % 256,
                    (x * 11 + y * 7 + seed * 2) % 256,
                    (x * 17 + y * 13 + seed * 3 + 40) % 256,
                )
            )
    image.putdata(pixels)
    return image


def save_gradient(path: Path, size: tuple[int, int], seed: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    gradient_image(size, seed).save(path)
    return path


def save_solid(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def save_colorful(path: Path, size: tuple[int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = size
    image = Image.new("RGB", size, (250, 250, 250))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width // 2, height], fill=(220, 30, 30))
    draw.rectangle([width // 2, 0, width, height // 2], fill=(30, 200, 40))
    draw.rectangle([width // 2, height // 2, width, height], fill=(30, 60, 220))
    image.save(path)
    return path


@pytest.fixture
def harness(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    source = tmp_path / "Screenshots"
    source.mkdir()
    service.set_sources([source])

    class Harness:
        def __init__(self):
            self.context = context
            self.service = service
            self.source = source
            self.tmp = tmp_path

        def add(self, name, maker, *, payload_data=None, captured=None, ocr_text=None, recognize=True):
            path = self.source / name
            maker(path)
            if captured is not None:
                stamp = captured.timestamp()
                os.utime(path, (stamp, stamp))
            self.service.collect()
            if ocr_text is not None:
                self.service._ocr_engine = FakeOcr(ocr_text)
                self.service._ocr_checked = True
            if recognize:
                adapter = FakeVision(payload_data) if payload_data is not None else None
                self.service.recognize_and_archive(adapter)
            records = self.service.search("", limit=500)
            match = next((record for record in records if Path(record["source_path"]).name == name), None)
            assert match is not None, "未找到刚收集的截图：" + name
            return match

    return Harness()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from file_manager.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


# ---------------------------------------------------------------------------
# 语义命名、多标签、场景、视觉特征（视觉模型）
# ---------------------------------------------------------------------------


def test_semantic_naming_tags_scene_and_visual_from_vision_model(harness):
    record = harness.add(
        "Screenshot_20241201_103022.png",
        lambda path: save_gradient(path, (320, 180)),
        payload_data=payload(
            theme="表格数据",
            title="预算表",
            text="2024Q3预算表\n科目 金额\n合计 12000",
            semantic_name="2024Q3预算表-Excel截图",
            tags=["表格"],
            scene="处理表格数据",
            project="2024Q3预算",
            summary="第三季度预算表",
            visual={"has_face": False, "has_chart": True, "has_qr": False},
        ),
    )
    assert record["semantic_name"] == "2024Q3预算表-Excel截图"
    assert record["display_name"] == "2024Q3预算表-Excel截图"
    assert Path(record["storage_path"]).name == "2024Q3预算表-Excel截图.png"
    assert Path(record["storage_path"]).exists(), "库内副本应按语义名重命名"
    assert "表格" in record["tags"]
    assert record["scene"] == "处理表格数据"
    assert record["has_chart"] is True and record["has_face"] is False and record["has_qr"] is False
    assert record["name_source"] == "model"
    assert record["width"] == 320 and record["height"] == 180 and record["orientation"] == "landscape"
    assert record["dhash"] and record["ahash"]
    assert any(item["tag"] == "表格" for item in harness.service.all_tags())
    assert harness.service.stats()["named"] == 1


def test_ocr_naming_tags_person_entity_and_fulltext_without_vision_model(harness):
    captured = datetime.now().astimezone()
    record = harness.add(
        "微信图片_20241201001.png",
        lambda path: save_solid(path, (360, 640), (20, 160, 90)),
        payload_data=None,
        ocr_text="张三：\n合同条款里关于违约金的约定需要再确认一下",
        captured=captured,
    )
    assert record["recognize_status"] == "skipped"
    assert "合同条款" in (record["ocr_text"] or "")
    assert record["semantic_name"] == "微信聊天-张三-合同条款"
    assert Path(record["storage_path"]).name == "微信聊天-张三-合同条款.png"
    assert "聊天记录" in record["tags"]
    assert any(item["kind"] == "person" and item["value"] == "张三" for item in record["entities"])
    assert record["scene"] == "用微信沟通"
    assert record["source_app"] == "微信"
    # OCR 全文检索
    hits = harness.service.search("合同条款")
    assert [hit["id"] for hit in hits] == [record["id"]]
    # 实体字段筛选
    assert [hit["id"] for hit in harness.service.search("", entity_kinds=["person"])] == [record["id"]]
    assert [hit["id"] for hit in harness.service.search("", tags=["聊天记录"])] == [record["id"]]


def test_entities_multiple_kinds_and_invoice_amount_query(harness):
    invoice = harness.add(
        "invoice.png",
        lambda path: save_solid(path, (500, 320), (248, 248, 248)),
        payload_data=payload(
            theme="其他",
            title="电子发票",
            text=(
                "电子发票\n开票日期 2024年12月1日\n发票号码 12345678\n购买方 北京示例科技有限公司\n"
                "价税合计 ¥1,200.50\n订单号 A123456789\nhttps://example.com/inv"
            ),
            semantic_name="发票-北京示例科技有限公司",
            tags=["发票"],
            scene="报销/付款",
        ),
    )
    other = harness.add(
        "price.png",
        lambda path: save_solid(path, (400, 200), (250, 250, 250)),
        payload_data=payload(text="价格 ¥99.00", title="价格", semantic_name="价格截图", tags=[]),
    )
    kinds = {item["kind"] for item in invoice["entities"]}
    for expected in ("date", "amount", "company", "order_no", "invoice_no", "url"):
        assert expected in kinds, "缺少实体类型 " + expected
    amount = next(item for item in invoice["entities"] if item["kind"] == "amount" and "1,200" in item["value"])
    assert amount["normalized"] == "1200.5"
    company = next(item for item in invoice["entities"] if item["kind"] == "company")
    assert company["value"] == "北京示例科技有限公司"
    assert next(item for item in invoice["entities"] if item["kind"] == "invoice_no")["value"] == "12345678"
    # “那张有发票金额的图”
    hits = harness.service.search("那张有发票金额的图")
    assert [hit["id"] for hit in hits] == [invoice["id"]]
    assert [hit["id"] for hit in harness.service.search("", entity_value="12345678")] == [invoice["id"]]
    assert {hit["id"] for hit in harness.service.search("", entity_kinds=["amount"])} == {invoice["id"], other["id"]}
    facets = {item["kind"]: item["label"] for item in harness.service.entity_facets()}
    assert facets.get("amount") == "金额" and facets.get("company") == "公司"
    assert any("北京示例科技有限公司" in item["value"] for item in harness.service.entity_values("company"))


# ---------------------------------------------------------------------------
# 自然语言搜索、时间限定、场景、视觉特征
# ---------------------------------------------------------------------------


def test_natural_language_time_error_scene_and_visual_filters(harness):
    now = datetime.now().astimezone()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    last_week_wednesday = monday - timedelta(days=5) + timedelta(hours=10)
    error = harness.add(
        "err.png",
        lambda path: save_solid(path, (800, 450), (15, 15, 20)),
        payload_data=payload(
            theme="代码终端",
            title="运行报错",
            text="Traceback (most recent call last):\nImportError: cannot find module pandas",
            semantic_name="报错弹窗-ImportError",
            tags=["报错信息", "代码"],
            scene="调试代码",
            visual={"has_chart": False},
        ),
        captured=last_week_wednesday,
    )
    today = harness.add(
        "today.png",
        lambda path: save_solid(path, (300, 600), (245, 245, 245)),
        payload_data=payload(
            theme="聊天记录",
            title="聊天",
            text="李四：今天开会记得带电脑",
            semantic_name="聊天记录-李四",
            tags=["聊天记录", "会议"],
            scene="开会沟通",
        ),
        captured=now,
    )
    hits = harness.service.search("找一下上周那个显示报错弹窗的截图")
    ids = [item["id"] for item in hits]
    assert error["id"] in ids and today["id"] not in ids
    parsed = parse_screenshot_query("找一下上周那个显示报错弹窗的截图")
    assert parsed.time_label and "时间" in "；".join(parsed.explain)
    assert [item["id"] for item in harness.service.search("调试代码时截的")] == [error["id"]]
    assert [item["id"] for item in harness.service.search("开会时截的")] == [today["id"]]
    assert [item["id"] for item in harness.service.search("深色的截图")] == [error["id"]]
    assert [item["id"] for item in harness.service.search("横图")] == [error["id"]]


def test_visual_features_colors_layout_flags_and_filtering(harness):
    dark = harness.add(
        "dark.png",
        lambda path: save_solid(path, (300, 120), (18, 18, 22)),
        payload_data=payload(title="深色界面", semantic_name="深色界面-设置", tags=["设置"]),
    )
    light = harness.add(
        "light.png",
        lambda path: save_solid(path, (120, 300), (248, 248, 248)),
        payload_data=payload(title="白色文档", semantic_name="白色文档-文档", tags=["文档"]),
    )
    color = harness.add(
        "color.png",
        lambda path: save_colorful(path, (200, 200)),
        payload_data=payload(
            title="彩色图表",
            semantic_name="彩色图表",
            tags=["图表"],
            visual={"has_face": True, "has_chart": True, "has_qr": True},
        ),
    )
    assert dark["brightness"] == "dark" and dark["orientation"] == "landscape" and dark["color_style"] == "单色"
    assert light["brightness"] == "light" and light["orientation"] == "portrait" and light["dominant_color"] == "白"
    assert color["color_style"] == "彩色" and color["orientation"] == "square"
    assert color["dominant_color"] in {"红", "绿", "蓝"}
    assert color["has_face"] is True and color["has_chart"] is True and color["has_qr"] is True
    assert [item["id"] for item in harness.service.search("", brightness="dark")] == [dark["id"]]
    assert [item["id"] for item in harness.service.search("", orientation="portrait")] == [light["id"]]
    assert [item["id"] for item in harness.service.search("", has_face=True)] == [color["id"]]
    assert [item["id"] for item in harness.service.search("", has_chart=True)] == [color["id"]]
    assert {item["id"] for item in harness.service.search("", colors=["红", "绿", "蓝"])} == {color["id"]}
    assert [item["id"] for item in harness.service.search("含图表的彩色图")] == [color["id"]]


# ---------------------------------------------------------------------------
# 去重、保留最佳版本、隔离与恢复
# ---------------------------------------------------------------------------


def test_near_duplicates_keep_best_quarantine_and_restore(harness):
    base = gradient_image((200, 120), seed=3)
    small = harness.add(
        "small.png",
        lambda path: base.save(path),
        payload_data=payload(title="预算表-小图", semantic_name="预算表-小图", tags=["表格"]),
    )
    large_image = base.resize((400, 240), Image.LANCZOS)
    large = harness.add(
        "large.png",
        lambda path: large_image.save(path),
        payload_data=payload(title="预算表-大图", semantic_name="预算表-大图", tags=["表格"]),
    )
    groups = harness.service.near_duplicate_groups()
    assert len(groups) == 1
    group = groups[0]
    assert group["keep"]["screenshot_id"] == large["id"], "应保留分辨率更高的一张"
    assert [item["screenshot_id"] for item in group["others"]] == [small["id"]]
    similar = harness.service.search_similar(large["id"])
    assert [item["id"] for item in similar] == [small["id"]]
    plan = harness.service.plan_cleanup("near_duplicates")
    assert plan["count"] == 1 and plan["items"][0]["screenshot_id"] == small["id"]
    outcome = harness.service.apply_cleanup(plan)
    assert outcome["moved"] == 1 and outcome["failed"] == []
    assert not Path(small["storage_path"]).exists(), "非最佳版本应移入隔离区"
    assert (harness.source / "small.png").exists(), "来源原件保持原位置不动"
    assert [item["id"] for item in harness.service.search("")] == [large["id"]]
    assert harness.service.search_similar(large["id"]) == []
    assert harness.service.stats()["quarantined"] == 1
    batches = harness.service.list_quarantine()
    assert len(batches) == 1 and batches[0]["item_count"] == 1
    restored = harness.service.restore_batch(batches[0]["id"])
    assert restored["restored"] == 1 and not restored["failed"]
    assert Path(small["storage_path"]).exists()
    assert {item["id"] for item in harness.service.search("")} == {large["id"], small["id"]}
    assert harness.service.list_quarantine() == []


def test_exact_duplicate_sources_detected_quarantined_and_restored(harness):
    first = harness.source / "a.png"
    save_gradient(first, (160, 100), seed=1)
    duplicate = harness.source / "a (1).png"
    shutil.copy2(first, duplicate)
    report = harness.service.collect()
    assert report.new_count == 1 and report.duplicates == 1
    harness.service.recognize_and_archive(None)
    groups = harness.service.exact_duplicate_groups()
    assert len(groups) == 1 and groups[0]["kind"] == "source"
    assert groups[0]["others"][0]["origin_path"] == str(duplicate)
    assert groups[0]["others"][0]["dup_source_id"]
    plan = harness.service.plan_cleanup("exact_duplicates")
    assert plan["count"] == 1 and plan["items"][0]["origin_path"] == str(duplicate)
    outcome = harness.service.apply_cleanup(plan)
    assert outcome["moved"] == 1
    assert not duplicate.exists() and first.exists(), "只应隔离重复副本，保留原件"
    assert harness.service.exact_duplicate_groups() == []
    restored = harness.service.restore_batch(outcome["batch_id"])
    assert restored["restored"] == 1 and duplicate.exists()
    assert len(harness.service.exact_duplicate_groups()) == 1


def test_burst_scroll_group_merged_into_long_image_and_keep_best(harness):
    canvas = gradient_image((120, 1000), seed=5)
    now = datetime.now().astimezone()
    top = harness.add(
        "scroll1.png",
        lambda path: canvas.crop((0, 0, 120, 600)).save(path),
        payload_data=payload(title="滚动截图1", semantic_name="长图-滚动1", tags=[]),
        captured=now - timedelta(seconds=60),
    )
    bottom = harness.add(
        "scroll2.png",
        lambda path: canvas.crop((0, 400, 120, 1000)).save(path),
        payload_data=payload(title="滚动截图2", semantic_name="长图-滚动2", tags=[]),
        captured=now - timedelta(seconds=30),
    )
    groups = harness.service.burst_groups()
    assert len(groups) == 1
    group = groups[0]
    assert group["scroll_like"] is True and group["suggest"] == "merge"
    assert set(group["ids"]) == {top["id"], bottom["id"]}
    plan = harness.service.plan_cleanup("burst", ids=list(group["ids"]))
    assert plan["count"] == 1, "连拍/滚动同组只保留最佳一张"
    result = harness.service.merge_scroll_group(list(group["ids"]))
    assert result["ok"] is True
    assert result["overlaps"][0] > 0, "应检测到滚动截图之间的重叠区域"
    assert 800 <= result["height"] < 1200, "合并高度应约为 1000（1200 减去重叠）"
    assert Path(result["output"]).exists()
    merged = harness.service._enrich_one(result["screenshot_id"])
    assert merged is not None and merged["is_long"] is True
    outcome = harness.service.apply_cleanup(plan)
    assert outcome["moved"] == 1
    remaining = {item["id"] for item in harness.service.search("")}
    assert len({top["id"], bottom["id"]} & remaining) == 1, "清理后两份原始截图只应留下一份最佳版本"


def test_ephemeral_otp_and_qr_suggestions_and_cleanup(harness):
    now = datetime.now().astimezone()
    otp = harness.add(
        "otp.png",
        lambda path: save_solid(path, (1080, 1920), (250, 250, 250)),
        payload_data=payload(
            title="短信验证码",
            text="您的验证码是 839201，5分钟内有效，请勿泄露给他人",
            semantic_name="验证码-839201",
            tags=["验证码"],
            scene="登录验证",
        ),
        captured=now - timedelta(hours=2),
    )
    qr = harness.add(
        "qr.png",
        lambda path: save_solid(path, (600, 800), (250, 250, 250)),
        payload_data=payload(
            title="支付二维码",
            text="请使用微信扫码支付，二维码有效期 5 分钟",
            semantic_name="支付二维码",
            tags=["二维码", "支付"],
            scene="扫码支付",
        ),
        captured=now,
    )
    report = harness.service.ephemeral_suggestions()
    by_id = {item["record"]["id"]: item for item in report["items"]}
    assert by_id[otp["id"]]["kind"] == "otp" and by_id[otp["id"]]["ready_to_clean"] is True
    assert by_id[qr["id"]]["kind"] == "expired_qr" and by_id[qr["id"]]["ready_to_clean"] is False
    assert report["ready_count"] == 1
    plan = harness.service.plan_cleanup("ephemeral")
    assert plan["count"] == 1 and plan["items"][0]["screenshot_id"] == otp["id"]
    outcome = harness.service.apply_cleanup(plan)
    assert outcome["moved"] == 1
    assert [item["id"] for item in harness.service.search("")] == [qr["id"]]
    assert harness.service.restore_batch(outcome["batch_id"])["restored"] == 1
    assert {item["id"] for item in harness.service.search("")} == {otp["id"], qr["id"]}


def test_large_screenshots_analysis_and_advice(harness):
    large = harness.add(
        "huge.png",
        lambda path: save_gradient(path, (1600, 900), seed=9),
        payload_data=payload(title="大图", semantic_name="大图-截图", tags=[]),
    )
    report = harness.service.large_screenshots(min_bytes=1)
    assert report["items"], "应列出大体积截图"
    item = next(entry for entry in report["items"] if entry["id"] == large["id"])
    assert item["megapixels"] == 1.44
    assert item["advice"]
    assert item["compressed_estimate"] is None or item["compressed_estimate"] > 0


# ---------------------------------------------------------------------------
# 人工纠正 + 反馈学习
# ---------------------------------------------------------------------------


def test_manual_name_and_tag_corrections_feed_back(harness):
    first = harness.add(
        "a.png",
        lambda path: save_gradient(path, (300, 180), seed=2),
        payload_data=payload(
            theme="表格数据",
            title="预算表",
            text="2024Q3预算表\n科目 金额",
            semantic_name="预算表-表格截图",
            tags=["表格"],
        ),
    )
    updated = harness.service.rename_screenshot(first["id"], "2024Q3预算表-Excel截图")
    assert updated["semantic_name"] == "2024Q3预算表-Excel截图"
    assert updated["name_source"] == "manual"
    assert Path(updated["storage_path"]).name == "2024Q3预算表-Excel截图.png"
    assert updated["title"] == "2024Q3预算表-Excel截图"
    history = harness.service.feedback_summary()
    assert history["stats"].get("name", {}).get("accepted", 0) >= 1
    assert any(entry["corrected"] == "2024Q3预算表-Excel截图" for entry in history["hints"]["name_corrections"])
    # 没有视觉模型时，同类内容的新截图沿用用户的命名习惯
    second = harness.add(
        "b.png",
        lambda path: save_gradient(path, (320, 190), seed=7),
        payload_data=None,
        ocr_text="2024Q3预算表 明细\n科目 金额",
    )
    assert second["semantic_name"] == "2024Q3预算表-Excel截图"
    # 标签补充与纠正
    saved = harness.service.set_tags(first["id"], ["表格", "财务", "预算"])
    assert set(saved) == {"表格", "财务", "预算"}
    assert {item["id"] for item in harness.service.search("", tags=["财务"])} == {first["id"]}
    saved = harness.service.set_tags(first["id"], ["表格"])
    assert saved == ["表格"]
    assert harness.service.search("", tags=["财务"]) == []
    stats = harness.service.feedback_summary()["stats"]
    assert stats["tag_add"]["accepted"] >= 2 and stats["tag_remove"]["rejected"] >= 2


# ---------------------------------------------------------------------------
# 自动分组与时间线
# ---------------------------------------------------------------------------


def test_auto_group_timeline_and_source_groups(harness):
    now = datetime.now().astimezone()
    first = harness.add(
        "微信图片_001.png",
        lambda path: save_solid(path, (360, 640), (30, 160, 80)),
        payload_data=payload(
            theme="聊天记录",
            title="项目周会",
            text="张三：项目周会 记得带合同\n会议号 123 456 789",
            semantic_name="微信聊天-张三-项目周会",
            tags=["聊天记录", "会议"],
            scene="开会沟通",
            project="项目A",
        ),
        captured=now - timedelta(minutes=10),
    )
    second = harness.add(
        "微信图片_002.png",
        lambda path: save_solid(path, (360, 640), (30, 160, 90)),
        payload_data=payload(
            theme="聊天记录",
            title="项目周会纪要",
            text="张三：项目周会 会议纪要\n合同条款确认",
            semantic_name="微信聊天-张三-项目周会纪要",
            tags=["聊天记录", "会议"],
            scene="开会沟通",
            project="项目A",
        ),
        captured=now - timedelta(minutes=5),
    )
    harness.add(
        "report.png",
        lambda path: save_solid(path, (800, 500), (240, 240, 240)),
        payload_data=payload(
            theme="其他",
            title="月度报告",
            text="月度报告",
            semantic_name="月度报告-文档",
            tags=["文档"],
            scene="阅读文档",
        ),
        captured=now,
    )
    groups = harness.service.auto_group()
    assert groups, "同一项目的连续截图应聚成一组"
    meeting = next(group for group in groups if group["size"] >= 2)
    assert meeting["kind"] == "meeting"
    assert set(meeting["ids"]) == {first["id"], second["id"]}
    assert "会议" in meeting["name"] and "项目A" in meeting["name"]
    tree = harness.service.groups()
    assert tree["time"] and tree["source"] and tree["topic"]
    assert any(item["name"] == "微信" and item["count"] == 2 for item in tree["source"])
    buckets = harness.service.timeline()
    assert buckets and buckets[0]["label"].startswith("今天")
    assert sum(bucket["count"] for bucket in buckets) == 3


def test_scene_inference_rules_cover_common_scenarios():
    from file_manager.capabilities.screenshot_ai import infer_scene

    assert infer_scene(["代码", "报错信息"], "VS Code", "Traceback")[0] == "调试代码"
    assert infer_scene(["聊天记录", "会议"], "微信", "会议号")[0] == "开会沟通"
    assert infer_scene(["表格"], "Excel", "工作表")[0] == "处理表格数据"
    assert infer_scene(["发票", "支付"], "", "价税合计")[0] == "报销/付款"
    assert infer_scene(["地图"], "", "导航")[0] == "查路线"


# ---------------------------------------------------------------------------
# 后台实时管理
# ---------------------------------------------------------------------------


def test_background_manager_auto_manages_and_quarantines_near_duplicates(harness):
    service = harness.service
    now = datetime.now().astimezone()
    base = gradient_image((180, 110), seed=11)
    base.save(harness.source / "small.png")
    base.resize((360, 220), Image.LANCZOS).save(harness.source / "large.png")
    for name in ("small.png", "large.png"):
        stamp = now.timestamp()
        os.utime(harness.source / name, (stamp, stamp))
    default_payload = payload(
        theme="表格数据",
        title="预算表",
        text="2024Q3预算表\n科目 金额",
        semantic_name="2024Q3预算表-Excel截图",
        tags=["表格"],
        scene="处理表格数据",
        project="2024Q3预算",
    )
    service.adapter_factory = lambda: FakeVision(default_payload)
    first = service.run_background_cycle(auto_quarantine=False)
    assert first["collected"] == 2 and first["recognized_ok"] == 2
    assert first["named"] == 2 and first["tagged"] >= 2
    assert first["quarantined"] == 0
    assert first["topic_groups"] >= 1, "同一项目应自动聚类"
    assert len(service.search("")) == 2
    second = service.run_background_cycle(auto_quarantine=True)
    assert second["quarantined"] == 1, "近似重复应自动保留最佳版本、隔离另一份"
    assert len(service.search("")) == 1
    status = service.background_status()
    assert status["cycles"] == 2
    assert status["total_collected"] == 2 and status["total_named"] == 2
    assert status["last_report"]["collected"] == 0
    # 后台线程：开启后立即巡检并持续运行，关闭后停止
    before = status["cycles"]
    assert service.set_background_enabled(True) is True
    assert service.background_running is True
    deadline = time.time() + 8
    while time.time() < deadline and service.background_status()["cycles"] <= before:
        time.sleep(0.05)
    assert service.background_status()["cycles"] > before
    service.set_background_enabled(False)
    assert service.background_running is False
    assert service.background_enabled() is False
    service.shutdown()


# ---------------------------------------------------------------------------
# 界面：新页面与预览/洞察对话框可以构建并加载数据
# ---------------------------------------------------------------------------


def test_ui_page_preview_and_insights_dialog(harness, qapp):
    from file_manager.ui.screenshots_page import ScreenshotInsightsDialog, ScreenshotPreviewDialog, ScreenshotsPage

    record = harness.add(
        "Screenshot_001.png",
        lambda path: save_gradient(path, (300, 180), seed=4),
        payload_data=payload(
            theme="表格数据",
            title="预算表",
            text="2024Q3预算表\n科目 金额",
            semantic_name="2024Q3预算表-Excel截图",
            tags=["表格", "发票"],
            scene="处理表格数据",
        ),
    )
    page = ScreenshotsPage(harness.context)
    page.set_workspace(None)
    page.reload()
    assert page.grid.count() >= 1
    # 缩略图是逐个后台解码并立即回填的，不能一直空白
    deadline = time.time() + 6
    while time.time() < deadline and page.grid.item(0).icon().isNull():
        qapp.processEvents()
        time.sleep(0.02)
    assert not page.grid.item(0).icon().isNull(), "缩略图应流式加载并显示"
    page.search_edit.setText("预算表")
    page.reload()
    assert page._records
    page.search_edit.setText("")
    page.view_combo.setCurrentIndex(1)
    page.reload()
    assert page._records.get(record["id"]) is not None
    page.view_combo.setCurrentIndex(0)
    page.reload()
    dialog = ScreenshotPreviewDialog(record, Path(record["storage_path"]), page, service=harness.service)
    assert dialog.name_edit.text() == "2024Q3预算表-Excel截图"
    assert "表格" in dialog.tags_edit.text()
    dialog.name_edit.setText("2024Q3预算表-Excel截图-改")
    dialog._save_name()
    assert dialog.changed is True
    dialog._save_tags()
    dialog.close()
    insights = ScreenshotInsightsDialog(harness.service, page)
    for index in range(insights.tabs.count()):
        insights.tabs.setCurrentIndex(index)
    assert insights.tabs.count() == 6
    insights.close()
    page.stop_worker()
    page.close()


def test_deleting_source_screenshots_updates_library_count_and_keeps_orphan_backup(harness):
    now = datetime.now().astimezone()
    first = harness.add(
        "to_delete.png",
        lambda path: save_solid(path, (300, 180), (30, 80, 160)),
        payload_data=payload(title="待删除", semantic_name="待删除截图", tags=[]),
        captured=now,
    )
    second = harness.add(
        "keep.png",
        lambda path: save_solid(path, (300, 180), (160, 80, 30)),
        payload_data=payload(title="保留", semantic_name="保留截图", tags=[]),
        captured=now,
    )
    # 模拟旧版本遗留的失效库内路径：真实文件已经按语义名称归档到主题目录。
    harness.service.repo.update(
        first["id"],
        stored_rel_path="_inbox/重命名前的旧路径.png",
        updated_at="2026-12-28T00:00:00Z",
    )
    assert harness.service.stats()["total"] == 2
    (harness.source / "to_delete.png").unlink()
    pruned = harness.service.prune_missing_sources()
    assert pruned["removed"] == 1
    remaining = harness.service.search("")
    assert {item["id"] for item in remaining} == {second["id"]}
    assert harness.service.stats()["total"] == 1
    assert not Path(first["storage_path"]).exists()
    orphan_root = harness.context.paths.data_dir / "screenshots_orphaned"
    orphaned = list(orphan_root.rglob("*.png"))
    assert orphaned, "库内副本应备份到 screenshots_orphaned 而不是永久删除"
    assert orphaned[0].name == "待删除截图.png", "应按语义名称定位重命名后的真实库内副本"
    # 重新刷新统计时源文件已删除的记录不会复活
    assert harness.service.stats()["total"] == 1


def test_resolve_stored_path_falls_back_to_semantic_name_when_db_path_is_stale(harness):
    record = harness.add(
        "stale.png",
        lambda path: save_gradient(path, (320, 200), seed=6),
        payload_data=payload(
            theme="表格数据",
            title="预算表",
            semantic_name="预算表-Excel截图",
            tags=["表格"],
        ),
    )
    harness.service.repo.update(
        record["id"],
        stored_rel_path="表格数据/不存在的旧文件名.png",
        updated_at="2026-12-28T00:00:00Z",
    )
    stale = harness.service._enrich_one(record["id"])
    assert not Path(stale["storage_path"]).exists()
    resolved = harness.service.resolve_stored_path(stale)
    assert resolved is not None and resolved.is_file()
    assert resolved.name == "预算表-Excel截图.png"
