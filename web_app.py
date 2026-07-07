#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request, send_from_directory
from PIL import Image, ImageOps

from feishu_outfit_worker import compose_result, load_template, process_local_image
from make_outfit_demo import _REMBG_AVAILABLE as REMBG_AVAILABLE
from segment_fullbody import (
    AliyunCommoditySegmenter,
    AliyunFoodSegmenter,
    build_segmenter,
    cutout_single_commodity,
    cutout_single_food,
    segment_fullbody,
    web_backend_name,
)


ROOT = Path(__file__).resolve().parent
RUN_DIR = ROOT / "web_runs"
TEMPLATE_DIR = ROOT / "templates"

KINDS = {
    "top": "上衣",
    "bottom": "下装",
    "shoe": "鞋子",
    "bag": "包/配饰",
    "cap": "帽子",
}

SAMPLE_SOURCES = {
    "top": ROOT / "source_images" / "dress_shirt.jpg",
    "bottom": ROOT / "source_images" / "jeans.jpg",
    "shoe": ROOT / "source_images" / "sneaker.jpg",
    "bag": ROOT / "source_images" / "doctor_bag.jpg",
    "cap": ROOT / "source_images" / "baseball_cap.jpg",
}

ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp"}
MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_BATCH_GROUPS = 8
MIN_IMAGE_DIMENSION = 50
MAX_IMAGE_DIMENSION = 3000
GROUP_FILE_RE = re.compile(r"^group-(\d+)-(top|bottom|shoe|bag|cap)$")
BACKEND_LABELS = {
    "aliyun": "阿里云高质量模式",
}
ALIYUN_ITEM_BACKENDS = {
    "top": "aliyun-commodity",
    "bottom": "aliyun-commodity",
    "shoe": "aliyun-commodity",
    "bag": "aliyun-commodity",
    "cap": "aliyun-food",
}


class WebTask:
    def __init__(self, task_name: str):
        self.record_id = task_name
        self.task_name = task_name


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_IMAGE_BYTES * (MAX_BATCH_GROUPS * len(KINDS) + 2)


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Outfit Collage Workbench</title>
  <style>
    :root {
      color-scheme: light;
      --ink: #202124;
      --muted: #676b73;
      --faint: #8a8f98;
      --line: #ddd8ce;
      --paper: #f7f5ef;
      --panel: #fffdf9;
      --teal: #175f5b;
      --teal-quiet: #e7f0ed;
      --rust: #a8492f;
      --olive: #6f7847;
      --shadow: 0 18px 50px rgba(43, 39, 32, .08);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--paper);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", Arial, sans-serif;
      letter-spacing: 0;
    }
    .shell {
      min-height: 100vh;
      padding: 24px;
    }
    .app {
      max-width: 1440px;
      min-height: calc(100vh - 48px);
      margin: 0 auto;
      display: grid;
      grid-template-columns: minmax(360px, 440px) minmax(0, 1fr);
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      box-shadow: var(--shadow);
      overflow: hidden;
    }
    aside {
      background: #fffaf1;
      border-right: 1px solid var(--line);
      padding: 26px;
    }
    main {
      padding: 26px;
      display: grid;
      grid-template-rows: auto 1fr;
      gap: 18px;
      min-width: 0;
      background: #fbfaf7;
    }
    .brand {
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      margin-bottom: 24px;
    }
    .mark {
      width: 42px;
      height: 42px;
      border-radius: 8px;
      display: grid;
      place-items: center;
      color: #fff;
      background: var(--teal);
      font-weight: 760;
      font-size: 18px;
    }
    h1 {
      margin: 0 0 6px;
      font-size: 28px;
      line-height: 1.2;
      font-weight: 680;
    }
    .sub {
      margin: 0;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.6;
    }
    .stepper {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin-bottom: 18px;
    }
    .step {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      padding: 10px;
      min-height: 58px;
    }
    .step b {
      display: block;
      color: var(--ink);
      font-size: 13px;
      margin-bottom: 3px;
    }
    .step span {
      display: block;
      color: var(--faint);
      font-size: 12px;
      line-height: 1.3;
    }
    .fullbody {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      padding: 14px;
      margin-bottom: 16px;
    }
    .fullbody h3 {
      margin: 0 0 4px;
      font-size: 15px;
      font-weight: 680;
    }
    .fullbody p {
      margin: 0 0 12px;
      color: var(--faint);
      font-size: 12px;
      line-height: 1.5;
    }
    .fullbody-row {
      display: grid;
      grid-template-columns: 64px minmax(0, 1fr) auto;
      gap: 10px;
      align-items: center;
    }
    .fullbody input { display: none; }
    .fullbody .preview { width: 64px; height: 64px; }
    .fullbody small {
      display: block;
      color: var(--faint);
      font-size: 12px;
      overflow: hidden;
      white-space: nowrap;
      text-overflow: ellipsis;
    }
    .fullbody-actions {
      display: flex;
      gap: 8px;
      margin-top: 12px;
    }
    .fullbody-actions .pick { flex: 0 0 auto; }
    .or-divider {
      display: flex;
      align-items: center;
      gap: 10px;
      color: var(--faint);
      font-size: 12px;
      margin: 4px 0 14px;
    }
    .or-divider::before,
    .or-divider::after {
      content: "";
      flex: 1;
      height: 1px;
      background: var(--line);
    }
    .slots {
      display: grid;
      gap: 10px;
    }
    .slot {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      padding: 10px;
      display: grid;
      grid-template-columns: 72px minmax(0, 1fr) auto;
      gap: 10px;
      align-items: center;
      min-height: 76px;
      transition: border-color .18s ease, background .18s ease, transform .18s ease;
    }
    .slot:hover {
      border-color: #c8bda9;
      background: #fffdf9;
    }
    .slot strong {
      display: block;
      font-size: 15px;
      font-weight: 650;
      margin-bottom: 4px;
    }
    .slot small {
      display: block;
      color: var(--faint);
      font-size: 12px;
      max-width: 190px;
      overflow: hidden;
      white-space: nowrap;
      text-overflow: ellipsis;
    }
    .slot input { display: none; }
    .pick {
      min-width: 72px;
      min-height: 36px;
      border-radius: 8px;
      border: 1px solid #d4cec2;
      background: #f8f6ef;
      color: var(--ink);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 13px;
      font-weight: 650;
      cursor: pointer;
    }
    .preview {
      width: 56px;
      height: 56px;
      border-radius: 6px;
      border: 1px solid #e5dfd3;
      background: #f7f4ed;
      display: grid;
      place-items: center;
      overflow: hidden;
      color: var(--olive);
      font-size: 12px;
      font-weight: 700;
    }
    .preview img {
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: block;
    }
    .actions {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-top: 18px;
    }
    button, a.download {
      min-height: 44px;
      border-radius: 8px;
      border: 1px solid transparent;
      font: inherit;
      font-weight: 650;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      text-decoration: none;
    }
    button.primary { background: var(--teal); color: white; }
    button.secondary { background: #fff; border-color: var(--line); color: var(--ink); }
    button:disabled { opacity: .56; cursor: wait; }
    .status {
      margin-top: 14px;
      min-height: 42px;
      color: var(--teal);
      font-size: 14px;
      line-height: 1.5;
      background: var(--teal-quiet);
      border: 1px solid #d4e2de;
      border-radius: 8px;
      padding: 10px 12px;
    }
    .backend-state {
      display: flex;
      align-items: center;
      gap: 8px;
      min-height: 38px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      color: var(--muted);
      padding: 8px 10px;
      margin: -6px 0 18px;
      font-size: 13px;
      line-height: 1.3;
    }
    .backend-state::before {
      content: "";
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--teal);
      flex: 0 0 auto;
    }
    .layout-panel,
    .batch-panel {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      padding: 12px;
      margin-bottom: 16px;
    }
    .layout-panel summary {
      cursor: pointer;
      font-size: 15px;
      font-weight: 680;
    }
    .layout-grid {
      display: grid;
      gap: 10px;
      margin-top: 12px;
    }
    .layout-grid select,
    .layout-grid input[type=range] {
      width: 100%;
    }
    .layout-row {
      display: grid;
      grid-template-columns: 44px minmax(0, 1fr) 44px;
      gap: 8px;
      align-items: center;
      color: var(--muted);
      font-size: 12px;
    }
    .layout-row output {
      color: var(--ink);
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
    .batch-head {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      margin-bottom: 10px;
    }
    .batch-head h3 {
      margin: 0;
      font-size: 15px;
      font-weight: 680;
    }
    .batch-table-wrap {
      overflow-x: auto;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fffdf9;
    }
    .batch-table {
      width: 100%;
      min-width: 720px;
      border-collapse: collapse;
      table-layout: fixed;
    }
    .batch-table th,
    .batch-table td {
      border-bottom: 1px solid var(--line);
      border-right: 1px solid var(--line);
      padding: 8px;
      font-size: 12px;
      vertical-align: middle;
    }
    .batch-table th {
      color: var(--muted);
      background: #fbf7ef;
      font-weight: 650;
      text-align: left;
    }
    .batch-table tr:last-child th,
    .batch-table tr:last-child td {
      border-bottom: 0;
    }
    .batch-cell input {
      display: none;
    }
    .batch-pick {
      min-height: 34px;
      border: 1px solid #d4cec2;
      border-radius: 8px;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 0 8px;
      cursor: pointer;
      background: #fff;
      color: var(--muted);
      overflow: hidden;
      white-space: nowrap;
      text-overflow: ellipsis;
    }
    .mini-button {
      min-height: 34px;
      border-radius: 8px;
      border-color: var(--line);
      background: #fff;
      color: var(--ink);
      padding: 0 10px;
      font-size: 12px;
    }
    .batch-actions {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-top: 10px;
    }
    .toolbar {
      display: flex;
      gap: 12px;
      justify-content: space-between;
      align-items: center;
    }
    .toolbar h2 {
      margin: 0;
      font-size: 20px;
      font-weight: 680;
    }
    .toolbar-left {
      display: flex;
      gap: 12px;
      align-items: center;
      min-width: 0;
    }
    .badge {
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 8px 12px;
      color: var(--muted);
      background: #fff;
      font-size: 13px;
    }
    .result-shell {
      background: #fff;
      border: 1px solid var(--line);
      border-radius: 8px;
      display: grid;
      place-items: center;
      min-height: 680px;
      overflow: hidden;
      padding: 24px;
    }
    #result {
      max-width: min(100%, 720px);
      max-height: calc(100vh - 140px);
      object-fit: contain;
      box-shadow: 0 18px 55px rgba(31, 35, 40, .10);
      background: white;
    }
    .empty {
      width: min(100%, 620px);
      aspect-ratio: 7 / 9;
      border: 1px dashed #d7d2c8;
      border-radius: 8px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 14px;
      color: var(--muted);
      background: #fffefb;
      text-align: center;
      padding: 26px;
    }
    .empty-canvas {
      width: 188px;
      height: 246px;
      border: 1px solid #e5dfd3;
      border-radius: 8px;
      background:
        linear-gradient(#f1ede5 1px, transparent 1px),
        linear-gradient(90deg, #f1ede5 1px, transparent 1px),
        #fff;
      background-size: 28px 28px;
      position: relative;
    }
    .empty-canvas::before,
    .empty-canvas::after {
      content: "";
      position: absolute;
      border: 1px solid #d9d1c4;
      background: #faf7f0;
      border-radius: 6px;
    }
    .empty-canvas::before { width: 54px; height: 70px; left: 44px; top: 38px; }
    .empty-canvas::after { width: 64px; height: 42px; right: 36px; bottom: 52px; }
    .downloads {
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
    }
    .download {
      background: var(--rust);
      color: white;
      padding: 0 16px;
      visibility: hidden;
    }
    .download.ready { visibility: visible; }
    .batch-results {
      width: 100%;
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      align-self: start;
    }
    .batch-card {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      overflow: hidden;
    }
    .batch-card img {
      width: 100%;
      aspect-ratio: 7 / 9;
      object-fit: contain;
      background: white;
      display: block;
    }
    .batch-card footer {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      padding: 10px;
      color: var(--muted);
      font-size: 13px;
      border-top: 1px solid var(--line);
    }
    .batch-card a {
      color: var(--rust);
      font-weight: 650;
      text-decoration: none;
    }
    @media (max-width: 920px) {
      .shell { padding: 0; }
      .app { min-height: 100vh; border: 0; border-radius: 0; }
      .app { grid-template-columns: 1fr; }
      aside { border-right: 0; border-bottom: 1px solid var(--line); }
      main { padding: 18px; }
      .result-shell { min-height: 520px; }
      .toolbar { align-items: flex-start; flex-direction: column; }
      .stepper { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class="shell">
    <div class="app">
      <aside>
        <div class="brand">
          <div>
            <h1>穿搭图工作台</h1>
            <p class="sub">上传全身照或单品图，生成可下载的白底穿搭集合图。</p>
          </div>
          <div class="mark">CF</div>
        </div>
        <div class="backend-state" id="backendState" data-backend="{{ backend }}">{{ backend_label }}</div>
        <div class="stepper" aria-label="workflow">
          <div class="step"><b>1 上传</b><span>按品类放图</span></div>
          <div class="step"><b>2 抠图</b><span>自动裁边</span></div>
          <div class="step"><b>3 出图</b><span>套版生成</span></div>
        </div>
        <details class="layout-panel">
          <summary>版式调整</summary>
          <div class="layout-grid">
            <label>
              <span class="sub">当前槽位</span>
              <select id="layout-slot">
                {% for key, label in kinds.items() %}
                <option value="{{ key }}">{{ label }}</option>
                {% endfor %}
              </select>
            </label>
            <label class="layout-row"><span>X</span><input id="layout-x" type="range" min="0" max="1320" step="5"><output id="layout-x-out"></output></label>
            <label class="layout-row"><span>Y</span><input id="layout-y" type="range" min="0" max="1720" step="5"><output id="layout-y-out"></output></label>
            <label class="layout-row"><span>宽</span><input id="layout-w" type="range" min="80" max="1200" step="5"><output id="layout-w-out"></output></label>
            <label class="layout-row"><span>高</span><input id="layout-h" type="range" min="80" max="1400" step="5"><output id="layout-h-out"></output></label>
            <button class="secondary" type="button" id="layout-reset">还原版式</button>
          </div>
        </details>
        <div class="fullbody">
          <h3>整张全身照,自动分件</h3>
          <p>上传一张模特全身照,自动识别并分别抠出上衣/下装/鞋/包/帽,再套版生成。</p>
          <label class="fullbody-row">
            <span class="preview" id="preview-fullbody">人</span>
            <span>
              <strong>全身照</strong>
              <small id="file-fullbody">未选择图片</small>
            </span>
            <span class="pick">选择</span>
            <input id="fullbody-input" type="file" accept=".png,.jpg,.jpeg,.bmp,image/png,image/jpeg,image/bmp">
          </label>
          <div class="fullbody-actions">
            <button class="primary" type="button" id="segment" style="flex:1">自动分件生成</button>
          </div>
        </div>
        <div class="or-divider">或手动按品类上传</div>
        <form id="form">
          <div class="slots">
            {% for key, label in kinds.items() %}
            <label class="slot">
              <span class="preview" id="preview-{{ key }}">{{ loop.index }}</span>
              <span>
                <strong>{{ label }}</strong>
                <small id="file-{{ key }}">未选择图片</small>
              </span>
              <span class="pick">选择</span>
              <input name="{{ key }}" type="file" accept=".png,.jpg,.jpeg,.bmp,image/png,image/jpeg,image/bmp">
            </label>
            {% endfor %}
          </div>
          <div class="actions">
            <button class="primary" type="submit">生成结果图</button>
            <button class="secondary" type="button" id="sample">使用样例</button>
          </div>
        </form>
        <div class="or-divider">或批量表格上传</div>
        <section class="batch-panel">
          <div class="batch-head">
            <h3>批量表格</h3>
            <button class="mini-button" type="button" id="add-row">新增一行</button>
          </div>
          <div class="batch-table-wrap">
            <table class="batch-table" aria-label="批量上传表格">
              <thead>
                <tr>
                  <th style="width:70px">组</th>
                  {% for key, label in kinds.items() %}
                  <th>{{ label }}</th>
                  {% endfor %}
                  <th style="width:74px">操作</th>
                </tr>
              </thead>
              <tbody id="batch-body"></tbody>
            </table>
          </div>
          <div class="batch-actions">
            <button class="primary" type="button" id="batch-generate">批量生成</button>
            <button class="secondary" type="button" id="clear-batch">清空</button>
          </div>
        </section>
        <div class="status" id="status">待生成 · {{ backend_label }}。可以先点“使用样例”看效果。</div>
      </aside>
      <main>
        <div class="toolbar">
          <div class="toolbar-left">
            <h2>结果预览</h2>
            <span class="badge" id="runId">未生成</span>
          </div>
          <div class="downloads">
            <a class="download" id="downloadAll" href="#" download>下载全部</a>
            <a class="download" id="download" href="#" download>下载结果图</a>
          </div>
        </div>
        <section class="result-shell">
          <img id="result" alt="生成结果" hidden>
          <div class="batch-results" id="batchResults" hidden></div>
          <div class="empty" id="empty">
            <div class="empty-canvas" aria-hidden="true"></div>
            <span>生成后的穿搭图会显示在这里</span>
          </div>
        </section>
      </main>
    </div>
  </div>
  <script>
    const kinds = {{ kinds_json | safe }};
    const defaultSlots = {{ layout_slots_json | safe }};
    const canvasConfig = {{ canvas_json | safe }};
    const form = document.getElementById('form');
    const statusEl = document.getElementById('status');
    const result = document.getElementById('result');
    const batchResults = document.getElementById('batchResults');
    const empty = document.getElementById('empty');
    const runId = document.getElementById('runId');
    const download = document.getElementById('download');
    const downloadAll = document.getElementById('downloadAll');
    const batchBody = document.getElementById('batch-body');
    let batchRowSeq = 0;
    let currentSlots = JSON.parse(JSON.stringify(defaultSlots));

    function backendLabel(name) {
      const state = document.getElementById('backendState');
      if (state && state.dataset.backend === name) return state.textContent;
      return name === 'aliyun' ? '阿里云高质量模式' : '本地轻量抠图';
    }

    function setBusy(isBusy) {
      document.querySelectorAll('button').forEach(button => button.disabled = isBusy);
    }

    function clearDownloads() {
      download.classList.remove('ready');
      downloadAll.classList.remove('ready');
      download.removeAttribute('href');
      downloadAll.removeAttribute('href');
    }

    function showSingleResult(payload) {
      result.src = payload.result_url + `?t=${Date.now()}`;
      result.hidden = false;
      batchResults.hidden = true;
      batchResults.innerHTML = '';
      empty.hidden = true;
      runId.textContent = payload.run_id;
      download.href = payload.result_url;
      download.classList.add('ready');
      downloadAll.classList.remove('ready');
    }

    function showBatchResults(payload) {
      result.hidden = true;
      empty.hidden = true;
      batchResults.hidden = false;
      batchResults.innerHTML = '';
      for (const item of payload.results) {
        const card = document.createElement('article');
        card.className = 'batch-card';
        card.innerHTML = `
          <img src="${item.result_url}?t=${Date.now()}" alt="${item.group_label}">
          <footer>
            <span>${item.group_label} · ${item.item_count} 个单品</span>
            <a href="${item.result_url}" download="outfit-${item.group_index}.png">下载</a>
          </footer>
        `;
        batchResults.appendChild(card);
      }
      runId.textContent = payload.run_id;
      if (payload.results.length === 1) {
        // 只有一行结果时，顶部按钮直接下 PNG，不打包成 zip
        const only = payload.results[0];
        download.href = only.result_url;
        download.setAttribute('download', 'outfit.png');
        download.classList.add('ready');
        downloadAll.classList.remove('ready');
      } else {
        download.classList.remove('ready');
        if (payload.zip_url) {
          downloadAll.href = payload.zip_url;
          downloadAll.classList.add('ready');
        }
      }
    }

    function scrollToResultOnMobile() {
      if (window.matchMedia('(max-width: 920px)').matches) {
        document.querySelector('.toolbar').scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }

    function currentLayoutPayload() {
      return JSON.stringify({ slots: currentSlots });
    }

    const layoutSlot = document.getElementById('layout-slot');
    const layoutInputs = {
      x: document.getElementById('layout-x'),
      y: document.getElementById('layout-y'),
      w: document.getElementById('layout-w'),
      h: document.getElementById('layout-h'),
    };
    const layoutOutputs = {
      x: document.getElementById('layout-x-out'),
      y: document.getElementById('layout-y-out'),
      w: document.getElementById('layout-w-out'),
      h: document.getElementById('layout-h-out'),
    };

    function clampSlot(box) {
      const minSize = 80;
      box.x = Math.max(0, Math.min(Number(box.x), canvasConfig.width - minSize));
      box.y = Math.max(0, Math.min(Number(box.y), canvasConfig.height - minSize));
      box.w = Math.max(minSize, Math.min(Number(box.w), canvasConfig.width - box.x));
      box.h = Math.max(minSize, Math.min(Number(box.h), canvasConfig.height - box.y));
      return box;
    }

    function syncLayoutControls() {
      const box = clampSlot(currentSlots[layoutSlot.value]);
      for (const key of ['x', 'y', 'w', 'h']) {
        layoutInputs[key].value = box[key];
        layoutOutputs[key].textContent = box[key];
      }
    }

    function updateLayoutFromControls() {
      const box = currentSlots[layoutSlot.value];
      for (const key of ['x', 'y', 'w', 'h']) {
        box[key] = Number(layoutInputs[key].value);
      }
      clampSlot(box);
      syncLayoutControls();
    }

    layoutSlot.addEventListener('change', syncLayoutControls);
    for (const input of Object.values(layoutInputs)) {
      input.addEventListener('input', updateLayoutFromControls);
    }
    document.getElementById('layout-reset').addEventListener('click', () => {
      currentSlots = JSON.parse(JSON.stringify(defaultSlots));
      syncLayoutControls();
      statusEl.textContent = `已还原版式 · ${backendLabel(document.getElementById('backendState').dataset.backend)}`;
    });
    syncLayoutControls();

    for (const input of form.querySelectorAll('input[type=file]')) {
      input.addEventListener('change', () => {
        const img = document.getElementById(`preview-${input.name}`);
        const fileName = document.getElementById(`file-${input.name}`);
        const file = input.files[0];
        if (!file) {
          img.textContent = input.name;
          fileName.textContent = '未选择图片';
          return;
        }
        img.innerHTML = '';
        const preview = document.createElement('img');
        preview.src = URL.createObjectURL(file);
        preview.alt = file.name;
        img.appendChild(preview);
        fileName.textContent = file.name;
      });
    }

    async function generate(useSample) {
      const data = new FormData(form);
      if (useSample) data.set('use_sample', '1');
      data.set('layout', currentLayoutPayload());
      statusEl.textContent = '处理中';
      setBusy(true);
      clearDownloads();
      try {
        const response = await fetch('/api/generate', { method: 'POST', body: data });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || '生成失败');
        showSingleResult(payload);
        statusEl.textContent = `已完成 · ${payload.backend_label || backendLabel(payload.backend)} · 处理 ${payload.item_count} 个单品`;
        scrollToResultOnMobile();
      } catch (error) {
        statusEl.textContent = error.message;
      } finally {
        setBusy(false);
      }
    }

    form.addEventListener('submit', event => {
      event.preventDefault();
      generate(false);
    });
    document.getElementById('sample').addEventListener('click', () => generate(true));

    const fullbodyInput = document.getElementById('fullbody-input');
    fullbodyInput.addEventListener('change', () => {
      const img = document.getElementById('preview-fullbody');
      const fileName = document.getElementById('file-fullbody');
      const file = fullbodyInput.files[0];
      if (!file) {
        img.textContent = '人';
        fileName.textContent = '未选择图片';
        return;
      }
      img.innerHTML = '';
      const preview = document.createElement('img');
      preview.src = URL.createObjectURL(file);
      preview.alt = file.name;
      img.appendChild(preview);
      fileName.textContent = file.name;
    });

    async function segmentFullbody() {
      const file = fullbodyInput.files[0];
      if (!file) {
        statusEl.textContent = '请先选择一张全身照';
        return;
      }
      const data = new FormData();
      data.set('fullbody', file);
      data.set('layout', currentLayoutPayload());
      statusEl.textContent = '正在自动分件并合成';
      setBusy(true);
      clearDownloads();
      try {
        const response = await fetch('/api/segment', { method: 'POST', body: data });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || '分件失败');
        showSingleResult(payload);
        const backendName = payload.backend_label || backendLabel(payload.backend);
        const items = payload.items.length ? payload.items.join('、') : '无';
        statusEl.textContent = `已完成 · ${backendName} · 识别到:${items}`;
        scrollToResultOnMobile();
      } catch (error) {
        statusEl.textContent = error.message;
      } finally {
        setBusy(false);
      }
    }
    document.getElementById('segment').addEventListener('click', segmentFullbody);

    function refreshBatchLabels() {
      Array.from(batchBody.querySelectorAll('tr')).forEach((row, index) => {
        row.querySelector('.row-label').textContent = `第 ${index + 1} 组`;
      });
    }

    function addBatchRow() {
      if (batchBody.children.length >= {{ max_batch_groups | default(8) }}) {
        statusEl.textContent = '批量模式一次最多 8 组';
        return;
      }
      const rowIndex = batchRowSeq++;
      const row = document.createElement('tr');
      row.dataset.row = rowIndex;
      const cells = Object.entries(kinds).map(([key, label]) => `
        <td class="batch-cell">
          <label>
            <span class="batch-pick">选择</span>
            <input name="group-${rowIndex}-${key}" type="file" accept=".png,.jpg,.jpeg,.bmp,image/png,image/jpeg,image/bmp" aria-label="${label}">
          </label>
        </td>
      `).join('');
      row.innerHTML = `<th class="row-label"></th>${cells}<td><button class="mini-button" type="button" data-remove>移除</button></td>`;
      batchBody.appendChild(row);
      row.querySelectorAll('input[type=file]').forEach(input => {
        input.addEventListener('change', () => {
          const label = input.previousElementSibling;
          const file = input.files[0];
          label.textContent = file ? file.name : '选择';
        });
      });
      row.querySelector('[data-remove]').addEventListener('click', () => {
        row.remove();
        if (!batchBody.children.length) addBatchRow();
        refreshBatchLabels();
      });
      refreshBatchLabels();
    }

    function resetBatchRows() {
      batchBody.innerHTML = '';
      batchRowSeq = 0;
      addBatchRow();
      addBatchRow();
    }

    async function generateBatch() {
      const data = new FormData();
      let hasFile = false;
      for (const input of batchBody.querySelectorAll('input[type=file]')) {
        if (input.files[0]) {
          data.append(input.name, input.files[0]);
          hasFile = true;
        }
      }
      if (!hasFile) {
        statusEl.textContent = '请先在批量表格里选择图片';
        return;
      }
      data.set('layout', currentLayoutPayload());
      statusEl.textContent = '正在批量抠图并合成';
      setBusy(true);
      clearDownloads();
      try {
        const response = await fetch('/api/batch', { method: 'POST', body: data });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || '批量生成失败');
        showBatchResults(payload);
        statusEl.textContent = `已完成 · ${payload.backend_label || backendLabel(payload.backend)} · 生成 ${payload.results.length} 张结果图`;
        scrollToResultOnMobile();
      } catch (error) {
        statusEl.textContent = error.message;
      } finally {
        setBusy(false);
      }
    }

    document.getElementById('add-row').addEventListener('click', addBatchRow);
    document.getElementById('clear-batch').addEventListener('click', resetBatchRows);
    document.getElementById('batch-generate').addEventListener('click', generateBatch);
    resetBatchRows();
  </script>
</body>
</html>
"""


@app.get("/")
def index():
    backend = web_backend_name()
    template = load_template(TEMPLATE_DIR, "基础模板A")
    return render_template_string(
        PAGE,
        kinds=KINDS,
        backend=backend,
        backend_label=backend_label(backend),
        kinds_json=json.dumps(KINDS, ensure_ascii=False),
        layout_slots_json=json.dumps(template["slots"], ensure_ascii=False),
        canvas_json=json.dumps(template["canvas"], ensure_ascii=False),
        max_batch_groups=MAX_BATCH_GROUPS,
    )


@app.get("/runs/<path:filename>")
def runs(filename: str):
    return send_from_directory(RUN_DIR, filename)


@app.errorhandler(413)
def request_too_large(_error):
    return jsonify({"error": "上传内容太大；单张图片不能超过 3 MB"}), 413


@app.get("/api/status")
def status():
    backend = web_backend_name()
    return jsonify({
        "backend": backend,
        "backend_label": backend_label(backend),
        "item_backends": item_backends_for(backend),
    })


def backend_label(backend: str) -> str:
    if backend == "local":
        return "本地 rembg 抠图" if REMBG_AVAILABLE else "本地轻量抠图"
    return BACKEND_LABELS.get(backend, backend)


def item_backends_for(backend: str) -> dict[str, str]:
    if backend == "aliyun":
        return dict(ALIYUN_ITEM_BACKENDS)
    return {slot: "local" for slot in KINDS}


def segmenter_api_name(segmenter: object | None) -> str | None:
    if segmenter is None:
        return None
    return str(getattr(segmenter, "api_name", type(segmenter).__name__))


def layout_template_from_request() -> dict:
    template = load_template(TEMPLATE_DIR, "基础模板A")
    return apply_layout_overrides(template, request.form.get("layout", ""))


def apply_layout_overrides(template: dict, raw_layout: str) -> dict:
    normalized = json.loads(json.dumps(template))
    if not raw_layout:
        return normalized
    try:
        payload = json.loads(raw_layout)
    except json.JSONDecodeError as exc:
        raise ValueError("版式参数不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("版式参数格式不正确")

    slots_payload = payload.get("slots", payload)
    if not isinstance(slots_payload, dict):
        raise ValueError("版式槽位格式不正确")

    canvas = normalized["canvas"]
    canvas_w = int(canvas["width"])
    canvas_h = int(canvas["height"])
    slots = normalized["slots"]
    for slot, box in slots_payload.items():
        if slot not in slots:
            continue
        if not isinstance(box, dict):
            raise ValueError(f"{KINDS.get(slot, slot)} 的版式参数格式不正确")
        try:
            x = int(round(float(box["x"])))
            y = int(round(float(box["y"])))
            w = int(round(float(box["w"])))
            h = int(round(float(box["h"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{KINDS.get(slot, slot)} 的版式参数缺少 x/y/w/h") from exc
        if x < 0 or y < 0 or w < 80 or h < 80:
            raise ValueError(f"{KINDS.get(slot, slot)} 的版式参数超出范围")
        if x + w > canvas_w or y + h > canvas_h:
            raise ValueError(f"{KINDS.get(slot, slot)} 的版式位置超出画布")
        slots[slot] = {"x": x, "y": y, "w": w, "h": h}
    return normalized


def readable_error(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None) or str(exc)
    return f"{code}: {message}" if code else message


def validate_saved_image(path: Path, label: str) -> None:
    suffix = path.suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ValueError(f"{label} 格式不支持，请上传 PNG、JPG、JPEG 或 BMP")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"{label} 超过 3 MB，请压缩后再上传")
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
    except Exception as exc:
        raise ValueError(f"{label} 不是可读取的图片") from exc
    if width <= MIN_IMAGE_DIMENSION or height <= MIN_IMAGE_DIMENSION:
        raise ValueError(f"{label} 分辨率太小，需要大于 50x50")
    if width >= MAX_IMAGE_DIMENSION or height >= MAX_IMAGE_DIMENSION:
        raise ValueError(f"{label} 分辨率太大，需要小于 3000x3000")


def save_upload(upload, source_path: Path, label: str) -> Path:
    suffix = Path(upload.filename or "").suffix.lower() or ".jpg"
    if suffix not in ALLOWED_SUFFIXES:
        raise ValueError(f"{label} 格式不支持，请上传 PNG、JPG、JPEG 或 BMP")
    source_path = source_path.with_suffix(suffix)
    source_path.parent.mkdir(parents=True, exist_ok=True)
    upload.save(source_path)
    validate_saved_image(source_path, label)
    return source_path


def copy_sample(source: Path, destination: Path, label: str) -> Path:
    destination = destination.with_suffix(source.suffix)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.stat().st_size <= MAX_IMAGE_BYTES:
        shutil.copy2(source, destination)
    else:
        with Image.open(source) as image:
            normalized = ImageOps.exif_transpose(image)
            normalized.thumbnail((MAX_IMAGE_DIMENSION - 1, MAX_IMAGE_DIMENSION - 1), Image.Resampling.LANCZOS)
            rgb = normalized.convert("RGB")
            for quality in (88, 82, 74, 66, 58):
                rgb.save(destination, quality=quality, optimize=True)
                if destination.stat().st_size <= MAX_IMAGE_BYTES:
                    break
    validate_saved_image(destination, label)
    return destination


def process_web_cutout(
    source_path: Path,
    cutout_path: Path,
    slot: str,
    commodity_segmenter: AliyunCommoditySegmenter | None,
    food_segmenter: AliyunFoodSegmenter | None,
    slot_label: str | None = None,
) -> str:
    # Single-item uploads need whole-product foreground cutouts. Aliyun
    # SegmentCommodity preserves most item outlines. Caps are the exception after
    # live API comparison: SegmentFood removes model face/hair more reliably.
    if commodity_segmenter is not None:
        commodity_api = segmenter_api_name(commodity_segmenter)
        if commodity_api != "SegmentCommodity":
            raise RuntimeError(
                "单品上传后端配置错误：手动单品不能使用 "
                f"{commodity_api or '未知模型'}；请重启 Web 服务并确认路由配置"
            )

    if slot == "cap":
        if food_segmenter is not None:
            food_api = segmenter_api_name(food_segmenter)
            if food_api != "SegmentFood":
                raise RuntimeError(
                    "帽子槽位后端配置错误：帽子必须使用 SegmentFood，不能使用 "
                    f"{food_api or '未知模型'}"
                )
            cutout_single_food(source_path, cutout_path, food_segmenter)
            return "aliyun-food"
        if commodity_segmenter is not None:
            raise RuntimeError(
                "帽子槽位后端配置错误：阿里云模式必须使用 SegmentFood，"
                "不能回退到 SegmentCommodity 或 SegmentCloth；请重启 Web 服务并检查 /api/status"
            )

    if commodity_segmenter is not None:
        cutout_single_commodity(source_path, cutout_path, commodity_segmenter)
        return "aliyun-commodity"
    process_local_image(source_path, cutout_path)
    return "local"


def batch_uploads_by_group() -> dict[int, dict[str, object]]:
    groups: dict[int, dict[str, object]] = {}
    for field_name, upload in request.files.items():
        match = GROUP_FILE_RE.match(field_name)
        if not match or not upload or not upload.filename:
            continue
        group_index = int(match.group(1))
        slot = match.group(2)
        groups.setdefault(group_index, {})[slot] = upload
    return groups


@app.post("/api/generate")
def generate():
    run_id = uuid.uuid4().hex[:10]
    run_dir = RUN_DIR / run_id
    source_dir = run_dir / "sources"
    cutout_dir = run_dir / "cutouts"
    result_path = run_dir / "result.png"
    source_dir.mkdir(parents=True, exist_ok=True)

    use_sample = request.form.get("use_sample") == "1"
    try:
        template = layout_template_from_request()
    except ValueError as exc:
        return jsonify({"error": readable_error(exc)}), 400

    backend = web_backend_name()
    commodity_segmenter = AliyunCommoditySegmenter() if backend == "aliyun" else None
    food_segmenter = AliyunFoodSegmenter() if backend == "aliyun" else None
    cutouts: dict[str, Path] = {}
    manifest: list[dict[str, str]] = []

    for kind, label in KINDS.items():
        upload = request.files.get(kind)
        try:
            if upload and upload.filename:
                source_path = save_upload(upload, source_dir / kind, label)
            elif use_sample:
                source_path = copy_sample(SAMPLE_SOURCES[kind], source_dir / SAMPLE_SOURCES[kind].name, label)
            else:
                continue

            cutout_path = cutout_dir / f"{kind}.png"
            item_backend = process_web_cutout(source_path, cutout_path, kind, commodity_segmenter, food_segmenter, label)
        except ValueError as exc:
            return jsonify({"error": readable_error(exc)}), 400
        except Exception as exc:
            status_code = 502 if backend == "aliyun" else 422
            return jsonify({"error": f"{label} 抠图失败：{readable_error(exc)}"}), status_code

        cutouts[kind] = cutout_path
        manifest.append({
            "kind": kind,
            "label": label,
            "backend": item_backend,
            "source": str(source_path),
            "cutout": str(cutout_path),
        })

    if not cutouts:
        return jsonify({"error": "请至少上传一张图片，或点击使用样例"}), 400

    compose_result(WebTask(run_id), cutouts, template, result_path)
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return jsonify({
        "run_id": run_id,
        "backend": backend,
        "backend_label": backend_label(backend),
        "item_count": len(cutouts),
        "result_url": f"/runs/{run_id}/result.png",
    })


@app.post("/api/segment")
def segment():
    upload = request.files.get("fullbody")
    if not upload or not upload.filename:
        return jsonify({"error": "请先上传一张全身照"}), 400

    try:
        template = layout_template_from_request()
    except ValueError as exc:
        return jsonify({"error": readable_error(exc)}), 400

    run_id = uuid.uuid4().hex[:10]
    run_dir = RUN_DIR / run_id
    source_dir = run_dir / "sources"
    cutout_dir = run_dir / "cutouts"
    result_path = run_dir / "result.png"
    source_dir.mkdir(parents=True, exist_ok=True)

    try:
        source_path = save_upload(upload, source_dir / "fullbody", "全身照")
    except Exception as exc:
        return jsonify({"error": readable_error(exc)}), 400

    segmenter, backend = build_segmenter()
    try:
        cutouts = segment_fullbody(source_path, cutout_dir, segmenter)
    except Exception as exc:  # surface API/SDK errors to the page instead of a 500
        return jsonify({"error": f"分件失败：{readable_error(exc)}"}), 502

    if not cutouts:
        return jsonify({"error": "没有识别到可用单品，换一张更清晰的全身照试试"}), 422

    compose_result(WebTask(run_id), cutouts, template, result_path)
    manifest = [
        {
            "kind": kind,
            "label": KINDS.get(kind, kind),
            "backend": backend,
            "source": str(source_path),
            "cutout": str(path),
        }
        for kind, path in cutouts.items()
    ]
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return jsonify({
        "run_id": run_id,
        "backend": backend,
        "backend_label": backend_label(backend),
        "items": [KINDS.get(kind, kind) for kind in cutouts],
        "item_count": len(cutouts),
        "result_url": f"/runs/{run_id}/result.png",
    })


@app.post("/api/batch")
def batch_generate():
    groups = batch_uploads_by_group()
    if not groups:
        return jsonify({"error": "请至少在批量表格里上传一张图片"}), 400
    if len(groups) > MAX_BATCH_GROUPS:
        return jsonify({"error": f"批量模式一次最多 {MAX_BATCH_GROUPS} 组"}), 400

    try:
        template = layout_template_from_request()
    except ValueError as exc:
        return jsonify({"error": readable_error(exc)}), 400

    run_id = uuid.uuid4().hex[:10]
    run_dir = RUN_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    backend = web_backend_name()
    commodity_segmenter = AliyunCommoditySegmenter() if backend == "aliyun" else None
    food_segmenter = AliyunFoodSegmenter() if backend == "aliyun" else None
    results: list[dict[str, object]] = []
    manifest: list[dict[str, object]] = []

    for display_index, (group_index, uploads) in enumerate(sorted(groups.items()), start=1):
        group_label = f"第 {display_index} 组"
        group_dir = run_dir / f"group_{display_index}"
        source_dir = group_dir / "sources"
        cutout_dir = group_dir / "cutouts"
        result_path = group_dir / "result.png"
        cutouts: dict[str, Path] = {}
        group_manifest: list[dict[str, str]] = []

        for kind, label in KINDS.items():
            upload = uploads.get(kind)
            if not upload:
                continue
            item_label = f"{group_label}{label}"
            try:
                source_path = save_upload(upload, source_dir / kind, item_label)
                cutout_path = cutout_dir / f"{kind}.png"
                item_backend = process_web_cutout(source_path, cutout_path, kind, commodity_segmenter, food_segmenter, item_label)
            except ValueError as exc:
                return jsonify({"error": readable_error(exc)}), 400
            except Exception as exc:
                status_code = 502 if backend == "aliyun" else 422
                return jsonify({"error": f"{item_label} 抠图失败：{readable_error(exc)}"}), status_code

            cutouts[kind] = cutout_path
            group_manifest.append({
                "kind": kind,
                "label": label,
                "backend": item_backend,
                "source": str(source_path),
                "cutout": str(cutout_path),
            })

        if not cutouts:
            continue

        compose_result(WebTask(f"{run_id}-{display_index}"), cutouts, template, result_path)
        results.append({
            "group_index": group_index,
            "group_label": group_label,
            "item_count": len(cutouts),
            "result_url": f"/runs/{run_id}/group_{display_index}/result.png",
        })
        manifest.append({
            "group_index": group_index,
            "group_label": group_label,
            "items": group_manifest,
            "result": str(result_path),
        })

    if not results:
        return jsonify({"error": "批量表格里没有可处理的图片"}), 400

    manifest_path = run_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    zip_path = run_dir / "results.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for index, item in enumerate(results, start=1):
            result_url = str(item["result_url"])
            result_path = RUN_DIR / result_url.removeprefix("/runs/")
            archive.write(result_path, arcname=f"group_{index}.png")
        archive.write(manifest_path, arcname="manifest.json")

    return jsonify({
        "run_id": run_id,
        "backend": backend,
        "backend_label": backend_label(backend),
        "results": results,
        "zip_url": f"/runs/{run_id}/results.zip",
    })


if __name__ == "__main__":
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="127.0.0.1", port=5057, debug=False)
