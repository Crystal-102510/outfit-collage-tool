#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from make_outfit_demo import fit_into, open_rgb, paste_center, remove_light_background, trim_alpha


ROOT = Path(__file__).resolve().parent
DEFAULT_MOCK_TASKS = ROOT / "mock_tasks.json"
DEFAULT_TEMPLATE_DIR = ROOT / "templates"
DEFAULT_RUN_DIR = ROOT / "feishu_runs"


FIELD_DEFAULTS = {
    "task_name": "任务名",
    "status": "状态",
    "template": "模板",
    "top": "上衣",
    "bottom": "下装",
    "shoe": "鞋子",
    "bag": "包/配饰",
    "cap": "帽子",
    "result": "结果图",
    "note": "备注",
}

STATUS_PENDING = "待处理"
STATUS_RUNNING = "处理中"
STATUS_DONE = "已完成"
STATUS_FAILED = "失败"
STATUS_REVIEW = "需人工检查"


@dataclass
class OutfitTask:
    record_id: str
    task_name: str
    template_name: str
    fields: dict[str, Any]


def field_names() -> dict[str, str]:
    names = {}
    for key, default in FIELD_DEFAULTS.items():
        env_key = f"FEISHU_FIELD_{key.upper()}"
        names[key] = os.getenv(env_key, default)
    return names


def load_template(template_dir: Path, template_name: str) -> dict[str, Any]:
    slug = "basic_cleanfit" if template_name in ("", "基础模板A", "basic_cleanfit") else template_name
    path = template_dir / f"{slug}.json"
    if not path.exists():
        path = template_dir / "basic_cleanfit.json"
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_box(slot: dict[str, int]) -> tuple[int, int, int, int]:
    return (slot["x"], slot["y"], slot["x"] + slot["w"], slot["y"] + slot["h"])


def first_attachment(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str) and value.strip():
        return {"path": value.strip(), "name": Path(value.strip()).name}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                return item
            if isinstance(item, str) and item.strip():
                return {"path": item.strip(), "name": Path(item.strip()).name}
    if isinstance(value, dict):
        return value
    return None


def resolve_mock_path(path_text: str) -> Path:
    path = Path(path_text)
    if path.is_absolute():
        return path
    return ROOT / path


def process_local_image(source_path: Path, cutout_path: Path) -> Path:
    image = open_rgb(source_path)
    if image is None:
        raise ValueError(f"cannot open image: {source_path}")
    cutout = trim_alpha(remove_light_background(image))
    cutout_path.parent.mkdir(parents=True, exist_ok=True)
    cutout.save(cutout_path)
    return cutout_path


def compose_result(task: OutfitTask, cutouts: dict[str, Path], template: dict[str, Any], out_path: Path) -> None:
    canvas_cfg = template["canvas"]
    canvas = Image.new("RGBA", (canvas_cfg["width"], canvas_cfg["height"]), canvas_cfg.get("background", "white"))
    draw = ImageDraw.Draw(canvas)
    try:
        title_font = ImageFont.truetype("/System/Library/Fonts/HelveticaNeue.ttc", 58)
        small_font = ImageFont.truetype("/System/Library/Fonts/HelveticaNeue.ttc", 26)
    except OSError:
        title_font = ImageFont.load_default()
        small_font = ImageFont.load_default()

    draw.text((90, 70), template.get("title", task.task_name), fill=(25, 25, 25), font=title_font)
    draw.text((90, 140), template.get("subtitle", ""), fill=(120, 120, 120), font=small_font)

    slots = template["slots"]
    for kind, cutout_path in cutouts.items():
        if kind not in slots:
            continue
        cutout = Image.open(cutout_path).convert("RGBA")
        fitted = fit_into(cutout, normalize_box(slots[kind]))
        paste_center(canvas, fitted, normalize_box(slots[kind]))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, quality=95)


class MockBackend:
    def __init__(self, tasks_path: Path, output_path: Path | None = None):
        self.tasks_path = tasks_path
        self.output_path = output_path or tasks_path.with_name(tasks_path.stem + ".processed.json")
        self.data = json.loads(tasks_path.read_text(encoding="utf-8"))
        self.fields = field_names()

    def pending_tasks(self) -> list[OutfitTask]:
        tasks = []
        for record in self.data.get("records", []):
            fields = record.get("fields", {})
            if fields.get(self.fields["status"]) != STATUS_PENDING:
                continue
            tasks.append(
                OutfitTask(
                    record_id=record["record_id"],
                    task_name=fields.get(self.fields["task_name"], record["record_id"]),
                    template_name=fields.get(self.fields["template"], "基础模板A"),
                    fields=fields,
                )
            )
        return tasks

    def set_fields(self, record_id: str, updates: dict[str, Any]) -> None:
        for record in self.data.get("records", []):
            if record.get("record_id") == record_id:
                record.setdefault("fields", {}).update(updates)
                break
        self.output_path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    def materialize_attachment(self, attachment: dict[str, Any], destination: Path) -> Path:
        source = resolve_mock_path(attachment["path"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return destination

    def upload_result(self, record_id: str, result_path: Path) -> list[dict[str, str]]:
        return [{"path": str(result_path), "name": result_path.name}]


class FeishuBackend:
    BASE = "https://open.feishu.cn/open-apis"

    def __init__(self):
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError("real Feishu backend requires the requests package") from exc
        self.requests = requests
        self.app_id = require_env("FEISHU_APP_ID")
        self.app_secret = require_env("FEISHU_APP_SECRET")
        self.app_token = require_env("FEISHU_APP_TOKEN")
        self.table_id = require_env("FEISHU_TABLE_ID")
        self.fields = field_names()
        self.token = self.get_tenant_access_token()

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get_tenant_access_token(self) -> str:
        url = f"{self.BASE}/auth/v3/tenant_access_token/internal"
        resp = self.requests.post(url, json={"app_id": self.app_id, "app_secret": self.app_secret}, timeout=30)
        data = checked_json(resp)
        token = data.get("tenant_access_token")
        if not token:
            raise RuntimeError(f"tenant_access_token missing: {data}")
        return token

    def pending_tasks(self) -> list[OutfitTask]:
        url = f"{self.BASE}/bitable/v1/apps/{self.app_token}/tables/{self.table_id}/records"
        tasks = []
        page_token = None
        while True:
            params = {"page_size": 100}
            if page_token:
                params["page_token"] = page_token
            resp = self.requests.get(url, headers=self.headers(), params=params, timeout=30)
            data = checked_json(resp).get("data", {})
            for item in data.get("items", []):
                fields = item.get("fields", {})
                if fields.get(self.fields["status"]) != STATUS_PENDING:
                    continue
                tasks.append(
                    OutfitTask(
                        record_id=item["record_id"],
                        task_name=fields.get(self.fields["task_name"], item["record_id"]),
                        template_name=fields.get(self.fields["template"], "基础模板A"),
                        fields=fields,
                    )
                )
            if not data.get("has_more"):
                break
            page_token = data.get("page_token")
        return tasks

    def set_fields(self, record_id: str, updates: dict[str, Any]) -> None:
        url = f"{self.BASE}/bitable/v1/apps/{self.app_token}/tables/{self.table_id}/records/{record_id}"
        resp = self.requests.put(url, headers={**self.headers(), "Content-Type": "application/json"}, json={"fields": updates}, timeout=30)
        checked_json(resp)

    def materialize_attachment(self, attachment: dict[str, Any], destination: Path) -> Path:
        url = attachment.get("url") or attachment.get("tmp_url")
        if not url:
            raise ValueError(f"attachment has no download url: {attachment}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        resp = self.requests.get(url, headers=self.headers(), timeout=60)
        resp.raise_for_status()
        destination.write_bytes(resp.content)
        return destination

    def upload_result(self, record_id: str, result_path: Path) -> list[dict[str, str]]:
        url = f"{self.BASE}/drive/v1/medias/upload_all"
        with result_path.open("rb") as file_obj:
            resp = self.requests.post(
                url,
                headers=self.headers(),
                data={
                    "file_name": result_path.name,
                    "parent_type": "bitable_image",
                    "parent_node": self.app_token,
                    "size": str(result_path.stat().st_size),
                },
                files={"file": (result_path.name, file_obj, "image/png")},
                timeout=120,
            )
        data = checked_json(resp).get("data", {})
        file_token = data.get("file_token") or data.get("file", {}).get("file_token")
        if not file_token:
            raise RuntimeError(f"file_token missing after upload: {data}")
        return [{"file_token": file_token}]


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"missing required env var: {name}")
    return value


def checked_json(resp: Any) -> dict[str, Any]:
    resp.raise_for_status()
    data = resp.json()
    if data.get("code", 0) != 0:
        raise RuntimeError(f"Feishu API error: {data}")
    return data


def task_attachments(task: OutfitTask, fields: dict[str, str]) -> dict[str, dict[str, Any]]:
    mapping = {
        "top": fields["top"],
        "bottom": fields["bottom"],
        "shoe": fields["shoe"],
        "bag": fields["bag"],
        "cap": fields["cap"],
    }
    found = {}
    for kind, field_name in mapping.items():
        attachment = first_attachment(task.fields.get(field_name))
        if attachment:
            found[kind] = attachment
    return found


def process_task(backend: Any, task: OutfitTask, run_dir: Path, template_dir: Path) -> Path:
    fields = field_names()
    task_dir = run_dir / task.record_id
    source_dir = task_dir / "sources"
    cutout_dir = task_dir / "cutouts"
    result_path = task_dir / f"{task.task_name}.png"

    backend.set_fields(task.record_id, {fields["status"]: STATUS_RUNNING, fields["note"]: "正在抠图并合成结果图"})
    template = load_template(template_dir, task.template_name)
    cutouts: dict[str, Path] = {}

    attachments = task_attachments(task, fields)
    if not attachments:
        raise ValueError("no input attachments found")

    for kind, attachment in attachments.items():
        name = attachment.get("name") or f"{kind}.jpg"
        local_source = backend.materialize_attachment(attachment, source_dir / name)
        cutouts[kind] = process_local_image(local_source, cutout_dir / f"{kind}.png")

    compose_result(task, cutouts, template, result_path)
    result_attachment = backend.upload_result(task.record_id, result_path)
    backend.set_fields(
        task.record_id,
        {
            fields["result"]: result_attachment,
            fields["status"]: STATUS_DONE,
            fields["note"]: f"已生成结果图；处理 {len(cutouts)} 个单品",
        },
    )
    return result_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Process Feishu Bitable outfit-collage rows.")
    parser.add_argument("--backend", choices=["mock", "feishu"], default="mock")
    parser.add_argument("--tasks", type=Path, default=DEFAULT_MOCK_TASKS)
    parser.add_argument("--mock-output", type=Path)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument("--template-dir", type=Path, default=DEFAULT_TEMPLATE_DIR)
    parser.add_argument("--poll-seconds", type=int, default=0, help="0 means run once")
    args = parser.parse_args()

    while True:
        backend = MockBackend(args.tasks, args.mock_output) if args.backend == "mock" else FeishuBackend()
        tasks = backend.pending_tasks()
        if not tasks:
            print("no pending tasks")
        for task in tasks:
            try:
                result = process_task(backend, task, args.run_dir, args.template_dir)
                print(f"done {task.record_id}: {result}")
            except Exception as exc:
                print(f"failed {task.record_id}: {exc}")
                try:
                    fields = field_names()
                    backend.set_fields(task.record_id, {fields["status"]: STATUS_FAILED, fields["note"]: str(exc)})
                except Exception as update_exc:
                    print(f"also failed to update status: {update_exc}")

        if args.poll_seconds <= 0:
            break
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
