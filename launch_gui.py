#!/usr/bin/env python3
"""Chinese desktop UI: explain models and retain forecasts with observations."""
from __future__ import annotations

import csv
import copy
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta, timezone
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from history_store import HistoryStore
from model_explanations import MODEL_CATALOG, explain_model, compact_model_text, compact_ensemble_text, forecast_horizon_note
from scoring_profiles import (FACTOR_KEYS, ProfileStore, default_profile, make_profile,
                              save_profile_file, reweight_result)
from formula_reference import reference_text, reference_sections
from twilight_timing import build_twilight_analysis
from app_runtime import working_directory, worker_command

BASE = Path(__file__).resolve().parent
SHORT_MODEL_IDS = ("icon_d2", "icon_eu", "meteoswiss_icon_ch2")
WEEKLY_MODEL_ID = "ecmwf_ifs"
FINE_MODEL_ID = "meteoswiss_icon_ch1"
MODEL_IDS = SHORT_MODEL_IDS + (WEEKLY_MODEL_ID, FINE_MODEL_ID)
ENSEMBLE_CHOICES = {"瑞士 ICON-CH2 · 21成员": "meteoswiss_icon_ch2", "瑞士 ICON-CH1 · 11成员": "meteoswiss_icon_ch1",
                    "ECMWF IFS · 51成员（约25km）": "ecmwf_ifs025", "ECMWF AIFS · 51成员（约25km）": "ecmwf_aifs025"}
SKY_TYPES = {"不确定": "unknown", "云彩着色": "clouds", "少云天空渐变": "clear_gradient", "两者都有": "both"}
FORECAST_MODELS = ",".join(SHORT_MODEL_IDS)
QUALITY_NAMES = {0: "0 · 未见明显彩霞", 1: "1 · 一般", 2: "2 · 不错", 3: "3 · 很惊艳"}
OBSERVED_YES = "已观察，可以评价"
OBSERVED_NO = "没有观察 / 无法判断"
FACTOR_LABELS = {"canvas": "可着色云", "corridor": "来光通道", "view": "本地低云遮挡",
                 "rain": "降水", "transparency": "空气透明度"}


def profile_description(result):
    profile = result.get("scoring_profile") or {}
    if not isinstance(profile, dict) or not profile:
        return "参数方案：原始默认（旧记录未保存独立参数快照）"
    weights = profile.get("weights_pct", {})
    if not isinstance(weights, dict):
        weights = {}
    shares = "、".join(f"{FACTOR_LABELS[key]} {weights[key]:.2f}%" for key in FACTOR_KEYS
                       if isinstance(weights.get(key), (int, float)) and not isinstance(weights.get(key), bool)) or "未保存完整权重"
    return f"参数方案：{profile.get('name', '未命名')}\n相对权重：{shares}\n这些是公式敏感度权重，不是最终分数的加分占比。"


def zurich_today() -> date:
    try:
        return datetime.now(ZoneInfo("Europe/Zurich")).date()
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError("找不到瑞士时区数据。请先运行：py -3 -m pip install -r requirements.txt") from exc


def display_score(value) -> str:
    if value is None or value == "":
        return "未给分"
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return str(value)


def model_name(model: str) -> str:
    return MODEL_CATALOG.get(model, {}).get("name", model)


def local_stamp(value) -> str:
    if not value:
        return "—"
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            return str(value)[:16].replace("T", " ") + "（时区未知）"
        return moment.astimezone(ZoneInfo("Europe/Zurich")).strftime("%Y-%m-%d %H:%M")
    except (ValueError, ZoneInfoNotFoundError):
        return str(value)


def timing_label(row: dict) -> str:
    if row.get("prediction_id") is None:
        return "仅实况记录"
    if row.get("import_kind") == "archival_import" or row.get("timing_classification") == "imported_unverified":
        return "导入记录 · 时间未核验"
    if row.get("source") == "single-run":
        return "历史预报回测"
    if row.get("source") == "reconstruction":
        return "历史天气重建"
    if row.get("forecast_role") == "ensemble_diagnostic":
        return "集合诊断 · 提前保存" if row.get("is_prospective") else "集合诊断 · 临近或事后"
    if row.get("forecast_role") == "weekly_trend" or (row.get("snapshot") or {}).get("forecast_role") == "weekly_trend":
        return "一周趋势 · 提前保存" if row.get("is_prospective") else "一周趋势 · 临近或事后"
    if row.get("is_prospective"):
        return "提前保存的预报"
    return "临近或事后保存"


def observation_label(row: dict) -> str:
    observation = row.get("observation")
    if not observation:
        return "待反馈"
    if observation.get("observed") is False:
        return "未观察 / 无法判断"
    return QUALITY_NAMES.get(observation.get("quality"), "尚未评级")


def load_summary(folder: Path) -> list[dict]:
    json_path = folder / "summary.json"
    if json_path.exists():
        data = json.loads(json_path.read_text(encoding="utf-8-sig"))
        rows = data.get("results", []) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("预报结果应为数组")
        return [row for row in rows if isinstance(row, dict)]
    csv_path = folder / "summary.csv"
    if csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))
    return []


def open_folder(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def set_text(widget, content: str) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", content)
    widget.configure(state="disabled")


def model_detail_text(model: dict, result: dict) -> str:
    return compact_model_text(model, result)


def ensemble_history_snapshot(diagnostic: dict) -> dict:
    """Keep member evidence separate from the multi-model daily forecast."""
    saved = copy.deepcopy(diagnostic)
    quantiles = saved.get("quantiles") or {}
    score = quantiles.get("p50") if saved.get("quantiles_available") else None
    metadata = {key: saved[key] for key in ("scoring_profile", "scoring_profile_sha256", "formula_sha256", "base_formula_sha256", "algorithm_version", "base_algorithm_version") if key in saved}
    result = {"date": saved["date"], "source": "forecast", "forecast_role": "ensemble_diagnostic",
              "score": score, "status": saved.get("status"),
              "label": "集合成员天气指数中位数（非概率）", "sunset_local": saved.get("sunset_local"),
              "models": [{"model": "ensemble:" + saved.get("provider_model", "unknown"), "score": score,
                          "status": saved.get("status"), **metadata}],
              "ensemble_diagnostic": saved, **metadata}
    if saved.get("sunset_local"):
        sunset = datetime.fromisoformat(saved["sunset_local"])
        result["suggested_observation_start_local"] = (sunset - timedelta(minutes=30)).isoformat()
        result["suggested_observation_end_local"] = (sunset + timedelta(minutes=30)).isoformat()
    return result


def observation_timing_text(observation):
    details = (observation or {}).get("timing_details") or {}
    if not details:
        return ""
    times = "；".join(label + " " + local_stamp(details[key]) for key, label in (("onset_local", "开始"), ("peak_local", "最盛"), ("end_local", "结束")) if details.get(key))
    sky = next((label for label, value in SKY_TYPES.items() if value == details.get("sky_type")), "不确定")
    return f"时段反馈：{times or '未填写时刻'}；颜色：{details.get('colors') or '未填写'}；天空：{sky}"


class SunsetApp:
    def __init__(self, root: tk.Tk, store: HistoryStore | None = None) -> None:
        self.root = root
        self.root.title("巴塞尔晚霞 · v2.5")
        width, height = min(1100, root.winfo_screenwidth() - 70), min(900, root.winfo_screenheight() - 90)
        self.root.geometry(f"{max(860, width)}x{max(700, height)}")
        self.root.minsize(840, 680)
        self.today = zurich_today()
        self.store = store or HistoryStore()
        self.profile_store = ProfileStore(directory=self.store.path.parent / "profiles" if isinstance(self.store.path, Path) else None)
        self.profile_startup_warning = None
        try:
            self.active_profile = self.profile_store.load_active()
        except (OSError, ValueError) as exc:
            self.active_profile = default_profile()
            self.profile_startup_warning = str(exc)
        self.events = queue.Queue()
        self.stop_requested = threading.Event()
        self.process = None
        self.running = False
        self.last_output = None
        self.summary_before = None
        self.results = []
        self.result_ids = {}
        self.prediction_choices = {}
        self.history_rows = {}
        self.selected_result = None
        self.weekly_results = []
        self.weekly_ids = {}
        self.timing_result = None
        self.timing_analysis = None
        self.ensemble_diagnostic = None
        self.ensemble_prediction_id = None
        self.feedback_supersedes_id = None
        self.date_var = tk.StringVar(value=self.today.isoformat())
        self.status_var = tk.StringVar(value="就绪")
        self.model_vars = {model: tk.BooleanVar(value=model in SHORT_MODEL_IDS) for model in MODEL_IDS}
        self.active_profile_var = tk.StringVar(value="当前参数：" + self.active_profile["name"])
        self._style()
        self._build()
        self.refresh_history()
        if self.profile_startup_warning:
            messagebox.showwarning("参数方案读取失败", "暂时使用推荐默认；原文件保留。\n" + self.profile_startup_warning, parent=self.root)
        self.root.after(120, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _style(self):
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")
        self.root.configure(bg="#f5f3ef")
        self.root.option_add("*Font", ("Microsoft YaHei UI", 10))
        style.configure("TFrame", background="#f5f3ef")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("TLabel", background="#f5f3ef", foreground="#293a42", font=("Microsoft YaHei UI", 10))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 23, "bold"), foreground="#23373e")
        style.configure("Sub.TLabel", foreground="#79858a", font=("Microsoft YaHei UI", 9))
        style.configure("Card.TLabel", background="#ffffff", foreground="#293a42")
        style.configure("CardSub.TLabel", background="#ffffff", foreground="#79858a", font=("Microsoft YaHei UI", 9))
        style.configure("Score.TLabel", background="#ffffff", foreground="#bf674a", font=("Segoe UI", 44, "bold"))
        style.configure("CardValue.TLabel", background="#ffffff", foreground="#293a42", font=("Segoe UI", 20, "bold"))
        style.configure("Verdict.TLabel", background="#ffffff", foreground="#354c50", font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(12, 7), background="#ebe8e2", foreground="#35474f", borderwidth=0, relief="flat")
        style.map("TButton", background=[("active", "#e0dbd3"), ("disabled", "#eeebe6")], foreground=[("disabled", "#acb1b1")])
        style.configure("Accent.TButton", background="#bd674d", foreground="white", padding=(19, 8))
        style.map("Accent.TButton", background=[("active", "#a8553d"), ("disabled", "#d6b3a7")], foreground=[("disabled", "#ffffff")])
        style.configure("TMenubutton", background="#ebe8e2", foreground="#35474f", padding=(12, 7), borderwidth=0, relief="flat")
        style.configure("TEntry", fieldbackground="#ffffff", bordercolor="#e5e2dc", lightcolor="#e5e2dc", darkcolor="#e5e2dc", padding=7)
        style.configure("TCombobox", fieldbackground="#ffffff", padding=5)
        style.configure("TCheckbutton", background="#f5f3ef", font=("Microsoft YaHei UI", 10))
        style.configure("TNotebook", background="#f5f3ef", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 10), font=("Microsoft YaHei UI", 10), background="#f5f3ef", foreground="#7a8486", borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", "#ffffff")], foreground=[("selected", "#ad563e")])
        style.configure("Treeview", font=("Microsoft YaHei UI", 10), rowheight=35, background="#ffffff", fieldbackground="#ffffff", foreground="#3c4d55", borderwidth=0, relief="flat")
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"), background="#eaece8", foreground="#77827f", relief="flat", padding=(9, 8))
        style.map("Treeview", background=[("selected", "#f5e5dd")], foreground=[("selected", "#8b472f")])
        style.configure("TScrollbar", background="#d9ddd8", troughcolor="#f5f3ef", borderwidth=0, arrowsize=10)

    def _build(self):
        main = ttk.Frame(self.root, padding=(24, 18))
        main.pack(fill="both", expand=True)
        brand = ttk.Frame(main)
        brand.pack(fill="x", pady=(0, 18))
        icon = tk.Canvas(brand, width=48, height=48, background="#f5f3ef", highlightthickness=0)
        icon.pack(side="left", padx=(0, 12))
        icon.create_oval(5, 5, 43, 43, fill="#f0dfcf", outline="")
        icon.create_arc(13, 14, 35, 36, start=0, extent=180, fill="#c47751", outline="")
        icon.create_line(9, 26, 39, 26, fill="#c47751", width=2)
        icon.create_line(15, 33, 33, 33, fill="#d59a74", width=2)
        title = ttk.Frame(brand)
        title.pack(side="left")
        ttk.Label(title, text="巴塞尔晚霞", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title, text="BASEL  /  SUNSET", style="Sub.TLabel").pack(anchor="w", pady=(2, 0))
        ttk.Label(brand, text="瑞士当地时间", style="Sub.TLabel").pack(side="right", anchor="n", pady=10)
        top = ttk.Frame(main)
        top.pack(fill="x", pady=(0, 18))
        ttk.Entry(top, textvariable=self.date_var, width=12, font=("Segoe UI", 11)).pack(side="left")
        ttk.Button(top, text="今天", command=lambda: self._set_date(0)).pack(side="left", padx=(8, 3))
        ttk.Button(top, text="明天", command=lambda: self._set_date(1)).pack(side="left", padx=3)
        self.model_button = ttk.Menubutton(top, text="模型 · 3")
        model_menu = tk.Menu(self.model_button, tearoff=False, background="#ffffff", foreground="#35474f", activebackground="#f5e5dd", activeforeground="#8b472f")
        for model in MODEL_IDS:
            label = {"icon_d2": "ICON-D2 · 德国", "icon_eu": "ICON-EU · 欧洲", "meteoswiss_icon_ch2": "ICON-CH2 · 瑞士", "ecmwf_ifs": "ECMWF IFS", FINE_MODEL_ID: "ICON-CH1 · 瑞士1公里"}[model]
            model_menu.add_checkbutton(label=label, variable=self.model_vars[model], command=self._update_model_button)
        self.model_button.configure(menu=model_menu)
        self.model_button.pack(side="left", padx=(9, 4))
        self.predict_button = ttk.Button(top, text="查看预报", style="Accent.TButton", command=self._predict)
        self.predict_button.pack(side="left", padx=(6, 7))
        self.history_button = ttk.Button(top, text="历史回测", command=self._history)
        self.history_button.pack(side="left", padx=3)
        self.stop_button = ttk.Button(top, text="停止", command=self._stop, state="disabled")
        self.stop_button.pack(side="right")
        self.tabs = ttk.Notebook(main)
        self.tabs.pack(fill="both", expand=True)
        self.forecast_tab = ttk.Frame(self.tabs, padding=(14, 16))
        self.weekly_tab = ttk.Frame(self.tabs, padding=16)
        self.detail_tab = ttk.Frame(self.tabs, padding=14)
        self.models_tab = ttk.Frame(self.tabs, padding=16)
        self.diy_tab = ttk.Frame(self.tabs, padding=16)
        self.feedback_tab = ttk.Frame(self.tabs, padding=16)
        self.history_tab = ttk.Frame(self.tabs, padding=14)
        self.log_tab = ttk.Frame(self.tabs, padding=12)
        for frame, title in ((self.forecast_tab, "预报"), (self.weekly_tab, "未来一周"), (self.detail_tab, "时段"), (self.models_tab, "模型说明"), (self.diy_tab, "DIY"), (self.feedback_tab, "观察反馈"), (self.history_tab, "历史"), (self.log_tab, "日志")):
            self.tabs.add(frame, text=title)
        self._build_forecast()
        self._build_weekly()
        self._build_details()
        self._build_models()
        self._build_diy()
        self._build_feedback()
        self._build_history()
        self.log = scrolledtext.ScrolledText(self.log_tab, bg="#26383f", fg="#e7edeb", font=("Consolas", 10), wrap="word", state="disabled", relief="flat")
        self.log.pack(fill="both", expand=True)
        ttk.Label(main, textvariable=self.status_var, style="Sub.TLabel", wraplength=900).pack(anchor="w", pady=(10, 0))

    def _update_model_button(self):
        count = sum(bool(variable.get()) for variable in self.model_vars.values())
        self.model_button.configure(text=f"模型 · {count}")

    def _tree(self, parent, columns, height):
        box = ttk.Frame(parent)
        box.pack(fill="x", pady=(5, 9))
        box.columnconfigure(0, weight=1)
        tree = ttk.Treeview(box, columns=[c[0] for c in columns], show="headings", height=height)
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=55, anchor="w", stretch=key == columns[-1][0])
        tree.grid(row=0, column=0, sticky="ew")
        scrollbar = ttk.Scrollbar(box, command=tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(box, orient="horizontal", command=tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        return tree

    def _build_forecast(self):
        frame = self._scroll_content(self.forecast_tab)
        self.hero_date_var = tk.StringVar(value="选择一天，看看晚霞")
        self.hero_score_var = tk.StringVar(value="—")
        self.hero_verdict_var = tk.StringVar(value="等待预报")
        self.hero_sunset_var = tk.StringVar(value="—")
        self.hero_range_var = tk.StringVar(value="—")
        self.hero = ttk.Frame(frame, style="Card.TFrame", padding=(22, 16))
        self.hero.pack(fill="x", pady=(0, 16))
        self.hero.columnconfigure(1, weight=1)
        ttk.Label(self.hero, textvariable=self.hero_date_var, style="CardSub.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Label(self.hero, textvariable=self.hero_score_var, style="Score.TLabel").grid(row=1, column=0, sticky="w", rowspan=2, padx=(0, 24))
        ttk.Label(self.hero, textvariable=self.hero_verdict_var, style="Verdict.TLabel").grid(row=1, column=1, sticky="sw", pady=(4, 3))
        ttk.Label(self.hero, text="观赏指数 / 100 · 非概率", style="CardSub.TLabel").grid(row=2, column=1, sticky="nw")
        metrics = ttk.Frame(self.hero, style="Card.TFrame")
        metrics.grid(row=1, column=2, rowspan=2, sticky="e")
        for column, (label, variable) in enumerate((("日落", self.hero_sunset_var), ("模型范围", self.hero_range_var))):
            metric = ttk.Frame(metrics, style="Card.TFrame", padding=(18, 0))
            metric.grid(row=0, column=column, sticky="w")
            ttk.Label(metric, text=label, style="CardSub.TLabel").pack(anchor="w")
            ttk.Label(metric, textvariable=variable, style="CardValue.TLabel").pack(anchor="w", pady=(5, 0))
        self.ensemble_text = tk.Text(self.hero, height=2, width=1, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", bg="#ffffff", fg="#79858a", state="disabled", spacing1=3, spacing3=3, highlightthickness=0)
        self.ensemble_text.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(9, 0))
        set_text(self.ensemble_text, "选择日期，点击“查看预报”。")
        self.table = self._tree(frame, [("date", "日期", 105), ("score", "指数", 85), ("range", "模型范围", 110), ("sunset", "日落", 75), ("label", "判断", 230)], 2)
        self.table.bind("<<TreeviewSelect>>", self._select_result)
        self.result_list_box = self.table.master
        self.result_list_box.pack_forget()
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(0, 5))
        ttk.Label(bar, text="模型对比", font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        ttk.Label(bar, text="点击查看原因", style="Sub.TLabel").pack(side="right")
        self.model_table = self._tree(frame, [("model", "天气模型", 220), ("score", "指数", 75), ("low", "低云", 80), ("mid", "中云", 80), ("high", "高云", 80), ("status", "资料", 130)], 3)
        self.model_table.bind("<<TreeviewSelect>>", self._select_model)
        self.model_detail = scrolledtext.ScrolledText(frame, height=6, width=1, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", bg="#ffffff", fg="#4b5d62", padx=18, pady=13, spacing1=3, spacing3=3, state="disabled", highlightthickness=0)
        self.model_detail.pack(fill="both", expand=True, pady=(0, 10))
        set_text(self.model_detail, "这里显示所选模型的主要判断。")
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(2, 0))
        ttk.Button(actions, text="记录实际晚霞", command=self._feedback_for_active).pack(side="left")
        self.folder_button = ttk.Button(actions, text="结果文件", state="disabled", command=self._open_results)
        self.folder_button.pack(side="right")
        ttk.Button(actions, text="公式与来源", command=lambda: self.tabs.select(self.models_tab)).pack(side="right", padx=7)

    def _update_forecast_card(self, result=None, loading=False):
        if not hasattr(self, "hero_score_var"):
            return
        result = result or {}
        try:
            score = float(result["score"]) if result.get("score") is not None else None
            if score is not None and not 0 <= score <= 100:
                score = None
        except (TypeError, ValueError):
            score = None
        self.hero_date_var.set(result.get("date") or self.date_var.get())
        self.hero_score_var.set(display_score(score) if score is not None else "—")
        verdict = "值得关注" if score is not None and score >= 65 else "有机会" if score is not None and score >= 45 else "条件一般" if score is not None and score >= 25 else "条件偏弱" if score is not None else "资料不足"
        self.hero_verdict_var.set("正在读取天气…" if loading else verdict)
        self.hero_sunset_var.set(str(result.get("sunset_local", ""))[11:16] or "—")
        self.hero_range_var.set("—" if result.get("model_min") is None else f"{display_score(result['model_min'])}–{display_score(result.get('model_max'))}")

    def _scroll_content(self, host):
        """Keep diagnostic tables and actions reachable on smaller screens."""
        canvas = tk.Canvas(host, highlightthickness=0, background="#f5f3ef")
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        frame = ttk.Frame(canvas, padding=(0, 0, 10, 8))
        window = canvas.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        return frame

    def _build_ensemble(self):
        frame = self._scroll_content(self.ensemble_tab)
        ttk.Label(frame, text="集合预报", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="查看不同天气情景的评分范围。分位数不是发生概率。", style="Sub.TLabel", wraplength=700).pack(anchor="w", pady=(5, 8))
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.ensemble_choice_var = tk.StringVar(value=next(iter(ENSEMBLE_CHOICES)))
        ttk.Combobox(bar, textvariable=self.ensemble_choice_var, values=list(ENSEMBLE_CHOICES), state="readonly", width=36).pack(side="left")
        self.ensemble_button = ttk.Button(bar, text="查看集合", command=self._ensemble, style="Accent.TButton")
        self.ensemble_button.pack(side="left", padx=10)
        ttk.Label(frame, text="近期可选 CH1 / CH2；一周时效可选 IFS / AIFS。", style="Sub.TLabel", wraplength=700).pack(anchor="w", pady=(5, 8))
        self.ensemble_summary_var = tk.StringVar(value="选择模型，读取集合预报。")
        ttk.Label(frame, textvariable=self.ensemble_summary_var, wraplength=700, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", pady=5)
        self.member_table = self._tree(frame, [("member", "成员", 120), ("role", "类型", 100), ("score", "条件指数", 100), ("status", "数据状态", 150)], 6)
        self.member_table.bind("<<TreeviewSelect>>", self._select_member)
        self.member_detail = scrolledtext.ScrolledText(frame, height=7, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", state="disabled")
        self.member_detail.pack(fill="both", expand=True)
        set_text(self.member_detail, "点击成员，查看它的判断。")
        ttk.Button(frame, text="记录实际晚霞", command=self._feedback_for_ensemble).pack(anchor="w", pady=(8, 0))

    def _ensemble(self):
        selected = self._date()
        if selected is None:
            return
        if selected < zurich_today():
            messagebox.showinfo("集合日期", "此接口只提供当前起报的集合，不能回测历史日期。", parent=self.root)
            return
        model = ENSEMBLE_CHOICES[self.ensemble_choice_var.get()]
        output = working_directory(BASE) / "results" / f"ensemble_{model}_{selected.isoformat()}"
        self._start(["--date", selected.isoformat(), "--model", model, "--output", str(output)], output, script_name="ensemble_forecast.py")

    def _show_ensemble(self, diagnostic, save_new=False):
        self.ensemble_diagnostic = copy.deepcopy(diagnostic)
        if save_new:
            self.ensemble_prediction_id = self.store.save_forecast(ensemble_history_snapshot(diagnostic), issued_at_utc=datetime.now(timezone.utc).isoformat())
            self.refresh_history()
        quantiles = diagnostic.get("quantiles") or {}
        summary = f"{diagnostic.get('date', '')} · {diagnostic.get('provider_name', '')}\n有效成员 {diagnostic.get('n_valid', 0)} / {diagnostic.get('n_requested', '—')}"
        if diagnostic.get("quantiles_available"):
            summary += f" · P10 {display_score(quantiles.get('p10'))} / 中位数 {display_score(quantiles.get('p50'))} / P90 {display_score(quantiles.get('p90'))}"
        else:
            summary += " · 资料不足，不显示分位数"
        self.ensemble_summary_var.set(summary)
        self.member_table.delete(*self.member_table.get_children())
        for index, member in enumerate(diagnostic.get("member_scores") or []):
            self.member_table.insert("", "end", iid=str(index), values=(member.get("member_name", index), "控制" if member.get("member_role") == "control" else "扰动", display_score(member.get("score")), member.get("status", "")))
        lines = ["点击成员，查看主要原因。分位数表示成员之间的分歧。"]
        if diagnostic.get("warnings"):
            lines.append(str(diagnostic["warnings"][0]))
        if diagnostic.get("error"):
            lines.append(str(diagnostic["error"]))
        set_text(self.member_detail, "\n".join(lines))

    def _select_member(self, event=None):
        selection = self.member_table.selection()
        if not selection or not self.ensemble_diagnostic:
            return
        member = self.ensemble_diagnostic["member_scores"][int(selection[0])]
        result = {"date": self.ensemble_diagnostic.get("date"), "source": "forecast", "scoring_profile": self.ensemble_diagnostic.get("scoring_profile")}
        model = dict(member, model=self.ensemble_diagnostic["provider_model"])
        lines = [member.get("member_name", ""), model_detail_text(model, result)]
        lines.append("\n这是一个可能天气过程，不能把该成员当作最终实况。")
        set_text(self.member_detail, "\n".join(lines))

    def _feedback_for_ensemble(self):
        if not self.ensemble_prediction_id:
            messagebox.showinfo("集合反馈", "请先读取并保存一份集合结果。", parent=self.root)
            return
        self._choose_prediction(self.ensemble_prediction_id)
        self.tabs.select(self.feedback_tab)

    def _build_weekly(self):
        frame = self.weekly_tab
        ttk.Label(frame, text="未来一周", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="ECMWF IFS · 远期看趋势，临近日落再确认。", style="Sub.TLabel", wraplength=780).pack(anchor="w", pady=(5, 10))
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.week_start_var = tk.StringVar(value=(zurich_today() + timedelta(days=1)).isoformat())
        ttk.Label(bar, text="起始日期").pack(side="left", padx=(0, 8))
        ttk.Entry(bar, textvariable=self.week_start_var, width=13).pack(side="left")
        self.week_button = ttk.Button(bar, text="查看7天", style="Accent.TButton", command=self._week)
        self.week_button.pack(side="left", padx=12)
        self.weekly_table = self._tree(frame, [("date", "日期", 110), ("lead", "提前天数", 80), ("score", "趋势指数", 90), ("sunset", "日落", 80), ("use", "用途与判断", 290)], 7)
        self.weekly_table.bind("<<TreeviewSelect>>", self._select_weekly_result)
        self.weekly_detail = scrolledtext.ScrolledText(frame, height=8, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", padx=10, pady=8, state="disabled")
        self.weekly_detail.pack(fill="both", expand=True)
        set_text(self.weekly_detail, "选择一天，查看主要原因。")
        ttk.Button(frame, text="记录当天晚霞", command=self._feedback_for_weekly).pack(anchor="w", pady=(9, 0))

    def _build_details(self):
        self.detail_sections = ttk.Notebook(self.detail_tab)
        self.detail_sections.pack(fill="both", expand=True)
        self.timing_tab = ttk.Frame(self.detail_sections, padding=8)
        self.geometry_tab = ttk.Frame(self.detail_sections, padding=8)
        self.ensemble_tab = ttk.Frame(self.detail_sections, padding=8)
        self.detail_sections.add(self.timing_tab, text="观察时段")
        self.detail_sections.add(self.geometry_tab, text="假设云高与地影")
        self.detail_sections.add(self.ensemble_tab, text="集合分歧")
        self._build_timing_details()
        self._build_ensemble()

    def _build_timing_details(self):
        timing_content = self._scroll_content(self.timing_tab)
        geometry_content = self._scroll_content(self.geometry_tab)
        toolbar = ttk.Frame(timing_content)
        toolbar.pack(fill="x", pady=(0, 5))
        ttk.Button(toolbar, text="计算天文时段", command=self._astronomy_only).pack(side="left")
        ttk.Label(toolbar, text="天气曲线", style="Sub.TLabel").pack(side="left", padx=(14, 7))
        self.timing_model_var = tk.StringVar(value="仅天文几何（无天气曲线）")
        self.timing_model_combo = ttk.Combobox(toolbar, textvariable=self.timing_model_var, state="readonly", width=34)
        self.timing_model_combo.pack(side="left", fill="x", expand=True)
        self.timing_model_combo.bind("<<ComboboxSelected>>", self._select_timing_model)
        self.timing_model_choices = {"仅天文几何（无天气曲线）": None}
        self.timing_model_combo.configure(values=list(self.timing_model_choices))
        self.timing_headline = tk.StringVar(value="选择预报日期或模型后，可查看日落前后两小时的条件变化。")
        ttk.Label(timing_content, textvariable=self.timing_headline, font=("Microsoft YaHei UI", 10, "bold"), wraplength=700).pack(anchor="w", pady=(3, 5))
        ttk.Label(timing_content, text="时段和色调仅供参考，实际变化取决于当天云层。", style="Sub.TLabel", wraplength=700).pack(anchor="w", pady=(0, 7))
        views = ttk.Notebook(timing_content)
        views.pack(fill="both", expand=True)
        timeline_frame, phase_frame = ttk.Frame(views, padding=5), ttk.Frame(views, padding=5)
        views.add(timeline_frame, text="时间线")
        views.add(phase_frame, text="阶段与色调")
        self.timing_table = self._tree(timeline_frame, [("time", "当地时间", 115), ("solar", "太阳高度 / °", 130), ("shadow", "中心地影高度 / km", 170), ("index", "天气条件指数", 140), ("phase", "观察阶段", 280)], 9)
        self.timing_table.bind("<<TreeviewSelect>>", self._select_timing_sample)
        self.timing_sample_detail = scrolledtext.ScrolledText(timeline_frame, height=6, wrap="word", font=("Microsoft YaHei UI", 10), state="disabled", relief="flat", padx=8, pady=7)
        self.timing_sample_detail.pack(fill="both", expand=True, pady=(3, 0))
        set_text(self.timing_sample_detail, "选择时刻，查看光照和天气条件。")
        self.phase_table = self._tree(phase_frame, [("phase", "观察阶段", 270), ("start", "开始 / 当地", 115), ("end", "结束 / 当地", 115), ("solar", "太阳高度范围 / °", 170)], 5)
        self.phase_table.bind("<<TreeviewSelect>>", self._select_phase)
        self.phase_detail = scrolledtext.ScrolledText(phase_frame, height=8, wrap="word", font=("Microsoft YaHei UI", 10), state="disabled", relief="flat", padx=9, pady=8)
        self.phase_detail.pack(fill="both", expand=True, pady=(5, 0))
        set_text(self.phase_detail, "选择阶段，查看可能的色调。")
        ttk.Label(geometry_content, text="云高敏感性情景 · 不是实际云高预报", font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        ttk.Label(geometry_content, text="比较不同假设云高的受光时段，不代表当天实际云高。", style="Sub.TLabel", wraplength=700).pack(anchor="w", pady=(5, 6))
        self.height_table = self._tree(geometry_content, [("height", "假设高度 / km", 145), ("center", "中心直射截止 / 当地", 185), ("first", "周边最早截止", 150), ("last", "周边最晚截止", 150), ("solar", "几何截止太阳高度 / °", 200)], 5)
        self.height_table.bind("<<TreeviewSelect>>", self._select_height_scenario)
        self.geometry_detail = scrolledtext.ScrolledText(geometry_content, height=12, wrap="word", font=("Microsoft YaHei UI", 10), state="disabled", relief="flat", padx=10, pady=8)
        self.geometry_detail.pack(fill="both", expand=True, pady=(5, 0))
        set_text(self.geometry_detail, "选择云高，查看受光时段。")
        self._timing_rows, self._timing_phases, self._height_scenarios = [], [], []
        self.timing_chosen_model = None

    @staticmethod
    def _timing_clock(value):
        if not value:
            return "—"
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if moment.tzinfo is not None:
                moment = moment.astimezone(ZoneInfo("Europe/Zurich"))
            return moment.strftime("%H:%M")
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            return "—"

    @staticmethod
    def _timing_number(value, decimals=2):
        import math
        return f"{value:.{decimals}f}" if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else "—"

    def _set_timing_result(self, result, model_id=None):
        """Show only saved extended weather; old results get astronomy fallback."""
        if not isinstance(result, dict):
            return
        self.timing_result = result
        models = [model for model in (result.get("models") or []) if isinstance(model, dict)]
        self.timing_model_choices = {"仅天文几何（无天气曲线）": None}
        for model in models:
            identity = model.get("model")
            if identity:
                has_weather = bool((model.get("twilight_analysis") or {}).get("weather_data", {}).get("available"))
                label = model_name(str(identity)) + (" · 已保存天气曲线" if has_weather else " · 无扩展天气曲线")
                self.timing_model_choices[label] = identity
        if model_id is None:
            model_id = next((model.get("model") for model in models if bool((model.get("twilight_analysis") or {}).get("weather_data", {}).get("available"))), None)
        elif not any(model.get("model") == model_id for model in models):
            model_id = None
        self.timing_chosen_model = model_id
        self.timing_model_combo.configure(values=list(self.timing_model_choices))
        chosen_label = next((label for label, identity in self.timing_model_choices.items() if identity == model_id), "仅天文几何（无天气曲线）")
        self.timing_model_var.set(chosen_label)
        selected = next((model for model in models if model.get("model") == model_id), None)
        analysis = (selected.get("twilight_analysis") if selected is not None else result.get("twilight_analysis"))
        self.timing_fallback_note = ""
        if not isinstance(analysis, dict) or not analysis.get("timeline"):
            try:
                analysis = build_twilight_analysis(date.fromisoformat(str(result["date"])),
                    result.get("latitude", 47.5596), result.get("longitude", 7.5886),
                    horizon_deg=result.get("horizon_deg", 0), profile=result.get("scoring_profile"))
                self.timing_fallback_note = "这份结果没有保存可用的扩展天气时间线（旧版结果也按此处理）；现仅重新计算天文几何，未从原有天气指数外推。"
            except Exception as exc:
                self.timing_analysis = None
                self.timing_headline.set("本次时段几何无法计算：" + str(exc))
                for tree in (self.timing_table, self.phase_table, self.height_table):
                    tree.delete(*tree.get_children())
                set_text(self.timing_sample_detail, "已有预报评分保持不变；没有补造天气或时段。")
                set_text(self.phase_detail, "没有可用的阶段数据。")
                set_text(self.geometry_detail, "没有可用的云高几何情景。")
                return
        self.timing_analysis = analysis
        self._render_timing()

    def _select_timing_model(self, event=None):
        result = self.timing_result
        if not isinstance(result, dict):
            return
        identity = self.timing_model_choices.get(self.timing_model_var.get())
        if identity is None:
            # Explicitly choosing astronomy must not auto-select the first
            # available model again or imply a combined weather curve.
            reduced = dict(result)
            reduced["models"] = []
            analysis = reduced.get("twilight_analysis")
            if isinstance(analysis, dict) and (analysis.get("weather_data") or {}).get("available"):
                reduced.pop("twilight_analysis", None)
            self._set_timing_result(reduced)
            self.timing_result = result
            self.timing_model_combo.configure(values=list(self.timing_model_choices_from_result(result)))
            self.timing_model_choices = self.timing_model_choices_from_result(result)
            return
        self._set_timing_result(result, model_id=identity)

    @staticmethod
    def timing_model_choices_from_result(result):
        choices = {"仅天文几何（无天气曲线）": None}
        for model in result.get("models") or []:
            if not isinstance(model, dict) or not model.get("model"):
                continue
            has_weather = bool((model.get("twilight_analysis") or {}).get("weather_data", {}).get("available"))
            choices[model_name(str(model["model"])) + (" · 已保存天气曲线" if has_weather else " · 无扩展天气曲线")] = model["model"]
        return choices

    def _astronomy_only(self):
        day = self._date()
        if day is None:
            return
        try:
            analysis = build_twilight_analysis(day, 47.5596, 7.5886)
            result = {"date": day.isoformat(), "latitude": 47.5596, "longitude": 7.5886,
                      "source": "astronomy_only", "models": [], "twilight_analysis": analysis}
            self._set_timing_result(result)
            self.tabs.select(self.detail_tab)
            self.detail_sections.select(self.timing_tab)
        except Exception as exc:
            messagebox.showerror("天文时段无法计算", str(exc), parent=self.root)

    def _render_timing(self, analysis=None):
        if analysis is not None:
            self.timing_analysis = analysis
        analysis = self.timing_analysis or {}
        self._timing_rows = [row for row in (analysis.get("timeline") or []) if isinstance(row, dict)]
        self._timing_phases = [row for row in (analysis.get("phases") or []) if isinstance(row, dict)]
        self._height_scenarios = [row for row in (analysis.get("height_scenarios") or []) if isinstance(row, dict)]
        weather = analysis.get("weather_data") or {}
        window = analysis.get("observation_window") or {}
        model_label = model_name(self.timing_chosen_model) if self.timing_chosen_model else "仅天文几何"
        self.timing_headline.set(f"{analysis.get('date', '')} · {model_label} · 参考日落 {self._timing_clock(analysis.get('reference_sunset_local'))}\n"
            f"条件性观察区间 {self._timing_clock(window.get('start_local'))}–{self._timing_clock(window.get('end_local'))}（+3°至−6°，编辑性选择）；天气输入 {weather.get('valid_samples', 0)}/{weather.get('requested_samples', len(self._timing_rows))} 个时刻可用。")
        names = {row.get("id"): row.get("label", "") for row in self._timing_phases}
        self.timing_table.delete(*self.timing_table.get_children())
        for i, row in enumerate(self._timing_rows):
            self.timing_table.insert("", "end", iid=str(i), values=(self._timing_clock(row.get("time_local")),
                self._timing_number(row.get("solar_elevation_deg")), self._timing_number(row.get("earth_shadow_height_km_at_center")),
                self._timing_number(row.get("weather_condition_index"), 1), names.get(row.get("phase_id"), "观察带以外")))
        self.phase_table.delete(*self.phase_table.get_children())
        for i, row in enumerate(self._timing_phases):
            band = row.get("solar_elevation_band_deg") or []
            band_text = " 至 ".join(self._timing_number(value, 1) for value in band) if band else "—"
            self.phase_table.insert("", "end", iid=str(i), values=(row.get("label", ""), self._timing_clock(row.get("start_local")), self._timing_clock(row.get("end_local")), band_text))
        self.height_table.delete(*self.height_table.get_children())
        for i, row in enumerate(self._height_scenarios):
            span = row.get("cutoff_range_local") or {}
            self.height_table.insert("", "end", iid=str(i), values=(self._timing_number(row.get("height_km"), 1),
                self._timing_clock(row.get("center_cutoff_local")), self._timing_clock(span.get("earliest")),
                self._timing_clock(span.get("latest")), self._timing_number(row.get("geometric_cutoff_solar_elevation_deg"), 3)))
        if self._timing_rows:
            index = next((i for i, row in enumerate(self._timing_rows) if row.get("minutes_from_sunset") == 0), 0)
            self.timing_table.selection_set(str(index))
            self.timing_table.see(str(index))
            self._select_timing_sample()
        if self._timing_phases:
            self.phase_table.selection_set("0")
            self._select_phase()
        if self._height_scenarios:
            self.height_table.selection_set("0")
            self._select_height_scenario()

    def _select_timing_sample(self, event=None):
        selection = self.timing_table.selection()
        if not selection:
            return
        row = self._timing_rows[int(selection[0])]
        analysis = self.timing_analysis or {}
        weather = analysis.get("weather_data") or {}
        text = [f"{local_stamp(row.get('time_local'))} · 距参考日落 {row.get('minutes_from_sunset', '—')} 分钟",
                f"太阳几何高度 {self._timing_number(row.get('solar_elevation_deg'))}°；中心参考球面上的地影边界高度 {self._timing_number(row.get('earth_shadow_height_km_at_center'))} km。",
                "天气条件指数 " + self._timing_number(row.get("weather_condition_index"), 1) + " /100；它不计算光谱或颜色，最高值不能解释为最红、最亮或最美的时刻。"]
        if row.get("weather_condition_index") is None:
            text.append("这个时刻没有可用的保存天气指数；仅有天文几何，未用其他时刻或模型补齐。")
        else:
            coverage = row.get("spatial_coverage") or {}
            text.append(f"此刻空间覆盖：云层区 {coverage.get('canvas', '—')}/5、来光通道 {coverage.get('corridor', '—')}/9。单时刻诊断不等同于当天7次中位值及其完整度上限。")
        text.append(f"天气序列/API间隔：{self._timing_number(weather.get('api_interval_minutes'), 0)} 分钟；5分钟显示来自插值，不代表5分钟原生预报。")
        source = analysis.get("source_metadata") or {}
        if source:
            text.extend([f"资料来源：{source.get('source') or '未保存'}；模型：{source.get('model') or '无'}。",
                         f"初始化：{local_stamp(source.get('run_initialization_utc'))}；天气取回：{local_stamp(source.get('weather_retrieved_at_utc'))}。这两者不等同于真实发布时间。"])
        if getattr(self, "timing_fallback_note", ""):
            text.append(self.timing_fallback_note)
        text.extend(str(warning) for warning in analysis.get("warnings", []) if isinstance(warning, str))
        set_text(self.timing_sample_detail, "\n".join(text))

    def _select_phase(self, event=None):
        selection = self.phase_table.selection()
        if not selection:
            return
        phase = self._timing_phases[int(selection[0])]
        text = [phase.get("label", ""), f"{self._timing_clock(phase.get('start_local'))}–{self._timing_clock(phase.get('end_local'))} · 瑞士当地时间",
                phase.get("conditional_color_context", "没有保存条件色调说明。"),
                "这些区间由太阳高度划分，是编辑性观察带，不是经过验证的晚霞颜色转换分钟。并非承诺依次出现黄、橙、红、粉或紫色。",
                "实际出现时间、强度和颜色取决于云高、云层光学厚度、来光遮挡、空气状态与观察方向。天气条件指数也不能提供颜色峰值。"]
        set_text(self.phase_detail, "\n\n".join(text))

    def _select_height_scenario(self, event=None):
        selection = self.height_table.selection()
        if not selection:
            return
        scenario = self._height_scenarios[int(selection[0])]
        height = scenario.get("height_km")
        text = [f"假设云点在参考球面上方 {self._timing_number(height, 1)} km；这不是本次实测或模型预报的云高。",
                scenario.get("interpretation", ""),
                "最早至最晚截止只表示不同假想位置的几何差异，不是置信区间。理想直射截止后仍可能有其他散射余晖，不能据此断言彩霞结束。",
                "不含折射、太阳圆面、真实山脊/建筑、其他云遮光或多次散射。参考日落所用0.833°约定没有再加入此直射几何。", "\n各假想云点的直射截止："]
        for point in scenario.get("point_cutoffs") or []:
            text.append(f"{point.get('point', '未命名')}：{self._timing_clock(point.get('cutoff_local'))}")
        text.append("\n逐时几何条件（可直射的假想点数 / 全部假想点数；不是概率或实测受光云量）：")
        for row in self._timing_rows:
            match = next((item for item in row.get("illumination") or [] if item.get("height_km") == height), None)
            if match is not None:
                text.append(f"{self._timing_clock(row.get('time_local'))}：{match.get('sunlit_points', '—')}/{match.get('total_points', '—')} 个假想点")
        set_text(self.geometry_detail, "\n".join(text))

    def _build_models(self):
        sections = ttk.Notebook(self.models_tab)
        sections.pack(fill="both", expand=True)
        overview, formulas = ttk.Frame(sections), ttk.Frame(sections)
        sections.add(overview, text="模型区别与云层解读")
        sections.add(formulas, text="完整公式、系数与来源")
        text = scrolledtext.ScrolledText(overview, wrap="word", font=("Microsoft YaHei UI", 11), relief="flat", padx=14, pady=10, state="disabled")
        text.pack(fill="both", expand=True)
        paragraphs = ["短期精细模型与一周趋势有什么区别？", "模型是不同团队计算的未来天气。它们预测云、雨和能见度；晚霞指数由本程序统一计算，并非气象机构直接发布的晚霞评分。精细网格能表达更小的天气结构，但不保证每一次都更准确。\n", "原有三个模型用于较近日期的局地比较。新增ECMWF IFS提供更长时效，在‘一周趋势’中单独逐日查看，用来提前筛选日期。越远的日期越不能依赖精确云缝和颜色强度。\n"]
        for model in MODEL_IDS:
            info = MODEL_CATALOG[model]
            paragraphs.extend([info.get("name", model), f"提供方：{info.get('provider', '')}", f"网格尺度：{info.get('nominal_resolution', '')}；大致预报时长：{info.get('horizon', '')}", f"关注区域：{info.get('geographical_focus', '')}"])
            for key, title in (("benefits", "适合了解"), ("limitations", "需要留意")):
                values = info.get(key, [])
                if isinstance(values, str):
                    values = [values]
                paragraphs.extend(title + "：" + str(v) for v in values)
            paragraphs.append("\n")
        paragraphs.extend(["为什么模型分数不同？", "它们可能对同一时刻的低云覆盖、云区位置、降水和来光方向判断不同。可先看分层云量，再点击模型查看具体原因。模型范围表示意见差异，不是概率区间。原有三个模型都属于ICON体系；新增ECMWF属于IFS体系，但各模型仍共享部分观测和天气信息，不能当成完全独立的证据。", "\n表中云层为什么不一样？", "表格显示观察点在日落前后约1小时的云量中位值，并四舍五入到整数。评分还采用周围25公里的5个云层采样点，以及日落方向40、100、180公里的9个来光采样点，因此表格的云量不能直接代替全部计算输入。0%也可能是很小的云量被取整。", "低、中、高云是分层覆盖比例，可以上下重叠，不要求三者合计100%。各数据产品的层高定义和插值处理可能不同；模型网格、起报时间、初始状态及云物理处理也会造成差异。应比较相同有效时刻的资料，并用临近卫星或现场观察核对。较多云、较高分或较细网格，都不能单独证明某个模型更准。", "\n一周预测应怎样使用？", "第1–2天用于初步安排，并用短期模型更新；第3–4天关注趋势是否持续；第5–7天只筛选候选日期，随更新可能明显改变。这里的提前量提示是使用建议，不是经过验证的置信概率；程序不会用任意折扣把远期指数改成概率。", "\n评分怎么看？", "65及以上：值得关注；45–64：有机会；25–44：条件有限；低于25：条件较弱。规则尚未校准，不能把90分读成90%成功概率。反馈会用于积累记录，目前不会自动修改算法。DIY会改变指数，也未经过历史校准。", "\n资料来源（可复制到浏览器）"])
        urls = list(dict.fromkeys(url for model in MODEL_IDS for url in MODEL_CATALOG[model].get("source_urls", [])))
        paragraphs.extend(urls)
        set_text(text, "\n".join(paragraphs))
        navigation = ttk.Frame(formulas)
        navigation.pack(fill="x", pady=(6, 4))
        ttk.Label(navigation, text="章节跳转").pack(side="left", padx=(0, 8))
        titles = [section['title'] for section in reference_sections()]
        chapter = ttk.Combobox(navigation, values=titles, state="readonly", width=56)
        chapter.pack(side="left", fill="x", expand=True)
        full = scrolledtext.ScrolledText(formulas, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", padx=14, pady=10, state="disabled")
        full.pack(fill="both", expand=True)
        set_text(full, reference_text())
        def jump(event=None):
            position = full.search(chapter.get(), "1.0", stopindex="end")
            if position:
                full.yview(position)
        chapter.bind("<<ComboboxSelected>>", jump)
        if titles:
            chapter.current(0)

    def _build_diy(self):
        canvas = tk.Canvas(self.diy_tab, highlightthickness=0, bg="#f5f3ef")
        scrollbar = ttk.Scrollbar(self.diy_tab, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        frame = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        ttk.Label(frame, text="DIY · 自定义评分", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, textvariable=self.active_profile_var, style="Sub.TLabel").pack(anchor="w", pady=(4, 8))
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.profile_choice_var = tk.StringVar()
        self.profile_combo = ttk.Combobox(bar, textvariable=self.profile_choice_var, state="readonly", width=28)
        self.profile_combo.pack(side="left")
        self.profile_combo.bind("<<ComboboxSelected>>", self._load_diy_profile)
        ttk.Button(bar, text="应用已保存方案", command=self._apply_diy_profile).pack(side="left", padx=8)
        ttk.Button(bar, text="恢复并应用推荐默认", command=self._reset_diy_profile).pack(side="left")
        namebar = ttk.Frame(frame)
        namebar.pack(fill="x", pady=(8, 5))
        ttk.Label(namebar, text="另存方案名").pack(side="left", padx=(0, 8))
        self.profile_name_var = tk.StringVar()
        ttk.Entry(namebar, textvariable=self.profile_name_var, width=28).pack(side="left")
        ttk.Label(namebar, text="自定义方案使用新名称，默认方案保留。", style="Sub.TLabel").pack(side="left", padx=10)
        grid = ttk.Frame(frame)
        grid.pack(fill="x", pady=5)
        for col, label in enumerate(("评分因素", "相对权重输入", "归一化占比 / 实际指数", "为什么包括它")):
            ttk.Label(grid, text=label, font=("Microsoft YaHei UI", 10, "bold")).grid(row=0, column=col, sticky="w", padx=(0, 15), pady=(0, 5))
        rationale = {"canvas": "云层提供能被夕阳染色的素材。", "corridor": "远处低中云会阻挡斜射阳光。",
                     "view": "本地低云会遮住观赏视线。", "rain": "降水常伴随遮蔽与光线衰减。", "transparency": "能见度影响远处云彩的可见程度。"}
        self.weight_vars, self.weight_effect_vars = {}, {}
        self._diy_loading = True
        for row, key in enumerate(FACTOR_KEYS, 1):
            ttk.Label(grid, text=FACTOR_LABELS[key]).grid(row=row, column=0, sticky="w", padx=(0, 15), pady=4)
            variable = tk.StringVar()
            self.weight_vars[key] = variable
            ttk.Spinbox(grid, from_=5, to=50, increment=1, textvariable=variable, width=12).grid(row=row, column=1, sticky="w", padx=(0, 15))
            effect = tk.StringVar()
            self.weight_effect_vars[key] = effect
            ttk.Label(grid, textvariable=effect).grid(row=row, column=2, sticky="w", padx=(0, 15))
            ttk.Label(grid, text=rationale[key], style="Sub.TLabel", wraplength=320).grid(row=row, column=3, sticky="w")
            variable.trace_add("write", self._diy_changed)
        self.diy_status_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.diy_status_var, style="Sub.TLabel", wraplength=730).pack(anchor="w", pady=(5, 3))
        ttk.Label(frame, text="每项输入及归一化后的占比均需在5–50%内；总占比归一化为100%。公式为 S=100×C^a×K^b×B^c×R^d×T^e，各指数=4.5×占比/100。因素在0–1之间，增加其占比通常会加重该项低值的惩罚；归一化也会改变其他因素。占比不是最终分数的加分比例。", style="Sub.TLabel", wraplength=730).pack(anchor="w", pady=(0, 6))
        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        ttk.Button(actions, text="归一化为100%", command=self._normalize_diy).pack(side="left")
        ttk.Button(actions, text="保存并应用方案", style="Accent.TButton", command=self._save_diy_profile).pack(side="left", padx=8)
        ttk.Button(actions, text="用当前预报预览差异", command=self._preview_diy).pack(side="left")
        self.diy_preview_text = scrolledtext.ScrolledText(frame, height=6, wrap="word", font=("Microsoft YaHei UI", 10), state="disabled", relief="flat", padx=8, pady=6)
        self.diy_preview_text.pack(fill="both", expand=True, pady=(8, 0))
        set_text(self.diy_preview_text, "先获取一次天气预报，再预览同一份天气输入在新权重下的指数。预览不会作为提前发布的预报写入历史；保存方案后，新获取的短期预报、一周趋势及回测都会使用它。缺资料不评分、覆盖不完整上限60等规则保持固定。")
        self._refresh_profile_choices()
        self._show_diy_profile(self.active_profile)

    def _refresh_profile_choices(self, selected_id=None):
        profiles = self.profile_store.list_profiles()
        self.profile_choices = {}
        counts = {}
        for profile in profiles:
            name = profile["name"]
            counts[name] = counts.get(name, 0) + 1
            label = name if counts[name] == 1 else f"{name}（{counts[name]}）"
            while label in self.profile_choices:
                counts[name] += 1
                label = f"{name}（{counts[name]}）"
            self.profile_choices[label] = profile["id"]
        self.profile_combo.configure(values=list(self.profile_choices))
        wanted = selected_id or self.active_profile['id']
        for label, identity in self.profile_choices.items():
            if identity == wanted:
                self.profile_choice_var.set(label)
                break

    def _show_diy_profile(self, profile):
        self._diy_loading = True
        self.diy_loaded_profile = profile
        self.profile_name_var.set(profile['name'])
        for key in FACTOR_KEYS:
            self.weight_vars[key].set(f"{profile['weights_pct'][key]:.2f}")
        self._diy_dirty = False
        self._diy_loading = False
        self._update_diy_effects(profile)

    def _diy_weights(self):
        if not self._diy_dirty:
            return dict(self.diy_loaded_profile['weights_pct'])
        weights = {key: float(self.weight_vars[key].get()) for key in FACTOR_KEYS}
        if any(not 5 <= value <= 50 for value in weights.values()):
            raise ValueError("每项权重输入请在5–50之间，且不能为非有限数值。")
        return weights

    def _draft_diy(self, name="未保存的DIY预览"):
        return make_profile(name, self._diy_weights(), normalize=True)

    def _update_diy_effects(self, profile):
        for key in FACTOR_KEYS:
            self.weight_effect_vars[key].set(f"{profile['weights_pct'][key]:.2f}% / {profile['exponents'][key]:.4f}")
        self.diy_status_var.set("归一化占比合计100%。编辑后需保存并应用，才影响下一次计算。当前使用：" + self.active_profile['name'])

    def _diy_changed(self, *args):
        if self._diy_loading:
            return
        self._diy_dirty = True
        try:
            self._update_diy_effects(self._draft_diy())
        except (ValueError, TypeError) as exc:
            self.diy_status_var.set("参数暂不可用：" + str(exc))
            for variable in self.weight_effect_vars.values():
                variable.set("待修正")

    def _normalize_diy(self):
        try:
            profile = self._draft_diy()
        except (ValueError, TypeError) as exc:
            messagebox.showerror("权重范围", str(exc), parent=self.root)
            return
        name = self.profile_name_var.get()
        self._show_diy_profile(profile)
        self.profile_name_var.set(name)
        self.diy_status_var.set("已归一化；尚未保存并应用。当前使用：" + self.active_profile['name'])

    def _load_diy_profile(self, event=None):
        try:
            profile = self.profile_store.load(self.profile_choices[self.profile_choice_var.get()])
            self._show_diy_profile(profile)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("读取方案失败", str(exc), parent=self.root)

    def _activate_profile(self, profile):
        self.profile_store.set_active(profile['id'])
        self.active_profile = profile
        self.active_profile_var.set("当前参数：" + profile['name'])
        self._show_diy_profile(profile)
        self.diy_status_var.set("已应用并记住：" + profile['name'] + "。下一次获取的预报、趋势和回测使用此方案；已有记录保留原参数。")

    def _apply_diy_profile(self):
        try:
            profile = self.profile_store.load(self.profile_choices[self.profile_choice_var.get()])
            self._activate_profile(profile)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("应用方案失败", str(exc), parent=self.root)

    def _reset_diy_profile(self):
        try:
            self._activate_profile(default_profile())
            self._refresh_profile_choices('default')
        except (OSError, ValueError) as exc:
            messagebox.showerror("保存默认选择失败", str(exc), parent=self.root)

    def _save_diy_profile(self):
        try:
            profile = self._draft_diy(self.profile_name_var.get().strip())
            self.profile_store.save(profile)
            self._activate_profile(profile)
            self._refresh_profile_choices(profile['id'])
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("保存方案失败", str(exc), parent=self.root)

    def _preview_diy(self):
        if self.selected_result is None:
            messagebox.showinfo("需要天气输入", "请先获取预报，再预览当前选中日期的权重变化。", parent=self.root)
            return
        try:
            preview = reweight_result(self.selected_result, self._draft_diy())
            lines = [f"日期：{preview['date']} · 同一份已保存天气输入", "原方案 → DIY预览（指数/100）",
                     f"综合：{display_score(self.selected_result.get('score'))} → {display_score(preview.get('score'))}"]
            original = {row.get('model'): row for row in self.selected_result.get('models', [])}
            for model in preview.get('models', []):
                lines.append(f"{model_name(model.get('model', ''))}：{display_score(original.get(model.get('model'), {}).get('score'))} → {display_score(model.get('score'))}")
            lines.extend(["", profile_description(preview), "预览使用保存的逐时系数，可能有微小舍入差异；没有时间线的旧记录不补造指数。此预览不写入预报历史，也不表示新权重已经更准确。"])
            set_text(self.diy_preview_text, "\n".join(lines))
        except (ValueError, TypeError, KeyError) as exc:
            messagebox.showerror("预览失败", str(exc), parent=self.root)

    def _build_feedback(self):
        # The optional observation times must remain reachable on a small
        # display; only this page scrolls, without changing other tab bindings.
        host = self.feedback_tab
        canvas = tk.Canvas(host, highlightthickness=0, background="#f5f3ef")
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        frame = ttk.Frame(canvas, padding=(0, 0, 12, 10))
        window = canvas.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        self.feedback_canvas = canvas
        ttk.Label(frame, text="把预报和实际看到的晚霞对应起来", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="记录保存在这台电脑，关闭程序后仍保留。没有实际观看或视野受阻时，选‘没有观察 / 无法判断’。实际时段与颜色可留空，不会从预报自动填写。", style="Sub.TLabel", wraplength=690).pack(anchor="w", pady=(5, 13))
        form = ttk.Frame(frame)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        self.feedback_prediction_var = tk.StringVar(value="不关联预报 · 仅记录实况")
        self.feedback_date_var = tk.StringVar(value=self.today.isoformat())
        self.observed_var = tk.StringVar(value="请选择观察状态")
        self.quality_var = tk.StringVar(value="")
        self.observed_time_var = tk.StringVar(value="")
        self.location_var = tk.StringVar(value="Basel")
        self.direction_var = tk.StringVar(value="不确定")
        self.onset_var = tk.StringVar(value="")
        self.peak_var = tk.StringVar(value="")
        self.end_var = tk.StringVar(value="")
        self.colors_var = tk.StringVar(value="")
        self.sky_type_var = tk.StringVar(value="不确定")
        self.feedback_timing_entries = {}
        rows = [("关联预报", "prediction"), ("观察日期", "date"), ("观察状态", "observed"), ("实际晚霞", "quality"), ("观察时间", "time"), ("观察位置", "location"), ("观看方向", "direction"),
                ("实际开始", "onset_local"), ("实际最美", "peak_local"), ("实际结束", "end_local"), ("看到的颜色", "colors"), ("天空类型", "sky_type")]
        for i, (label, key) in enumerate(rows):
            ttk.Label(form, text=label).grid(row=i, column=0, sticky="w", padx=(0, 14), pady=6)
            if key == "prediction":
                widget = ttk.Combobox(form, textvariable=self.feedback_prediction_var, state="readonly")
                self.prediction_combo = widget
                widget.bind("<<ComboboxSelected>>", self._prediction_choice_changed)
            elif key == "observed":
                widget = ttk.Combobox(form, textvariable=self.observed_var, values=[OBSERVED_YES, OBSERVED_NO], state="readonly")
                widget.bind("<<ComboboxSelected>>", self._observed_changed)
            elif key == "quality":
                widget = ttk.Combobox(form, textvariable=self.quality_var, values=list(QUALITY_NAMES.values()), state="disabled")
                self.quality_combo = widget
            elif key == "direction":
                widget = ttk.Combobox(form, textvariable=self.direction_var, values=["西 / 日落方向", "东 / 背向日落", "南", "北", "多个方向", "不确定"], state="readonly")
            elif key == "sky_type":
                widget = ttk.Combobox(form, textvariable=self.sky_type_var, values=list(SKY_TYPES), state="disabled")
                self.sky_type_combo = widget
            else:
                var = {"date": self.feedback_date_var, "time": self.observed_time_var, "location": self.location_var,
                       "onset_local": self.onset_var, "peak_local": self.peak_var, "end_local": self.end_var,
                       "colors": self.colors_var}[key]
                widget = ttk.Entry(form, textvariable=var)
                if key == "time":
                    self.observed_time_entry = widget
                    widget.configure(state="disabled")
                elif key in ("onset_local", "peak_local", "end_local"):
                    self.feedback_timing_entries[key] = widget
                    widget.configure(state="disabled")
                elif key == "colors":
                    self.colors_entry = widget
                    widget.configure(state="disabled")
            widget.grid(row=i, column=1, sticky="ew", pady=6)
            if key == "time" or key in ("onset_local", "peak_local", "end_local"):
                ttk.Label(form, text="瑞士当地 HH:MM；未知留空", style="Sub.TLabel").grid(row=i, column=2, padx=10)
            elif key == "date":
                ttk.Label(form, text="YYYY-MM-DD", style="Sub.TLabel").grid(row=i, column=2, padx=10)
            elif key == "colors":
                ttk.Label(form, text="可留空，最多100字", style="Sub.TLabel").grid(row=i, column=2, padx=10)
        ttk.Label(frame, text="时刻允许只填其中几项；只记实际看到的变化。夏令时重复时段可填02:30+02:00或完整ISO时间。", style="Sub.TLabel", wraplength=690).pack(anchor="w", pady=(8, 0))
        ttk.Label(frame, text="补充观察（持续时间、云或建筑遮挡等）").pack(anchor="w", pady=(12, 5))
        self.feedback_notes = scrolledtext.ScrolledText(frame, height=5, wrap="word", font=("Microsoft YaHei UI", 10))
        self.feedback_notes.pack(fill="x")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="保存反馈", style="Accent.TButton", command=self._save_feedback).pack(side="left")
        ttk.Button(buttons, text="清空并记录新观察", command=self._clear_feedback).pack(side="left", padx=10)
        self.feedback_status = tk.StringVar(value="尚未保存反馈")
        ttk.Label(frame, textvariable=self.feedback_status, style="Sub.TLabel", wraplength=690).pack(anchor="w", pady=(9, 0))

    def _build_history(self):
        frame = self.history_tab
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        for label, action in (("刷新", self.refresh_history), ("查看 / 修改反馈", self._history_to_feedback), ("导出CSV", self._export_history), ("导入旧预报", self._import_predictions), ("打开记录文件夹", self._open_history_folder)):
            ttk.Button(buttons, text=label, command=action).pack(side="left", padx=(0, 7))
        self.history_table = self._tree(frame, [("date", "日期", 100), ("score", "综合", 65), ("d2", "德国精细", 80), ("eu", "欧洲区域", 80), ("ch2", "瑞士CH2", 80), ("ifs", "一周ECMWF", 95), ("ch1", "瑞士CH1", 80), ("profile", "参数方案", 130), ("obs", "实际观察", 150), ("kind", "记录类型", 150)], 9)
        self.history_table.bind("<<TreeviewSelect>>", self._history_selected)
        self.history_table.bind("<Double-1>", lambda event: self._history_to_feedback())
        self.history_detail = scrolledtext.ScrolledText(frame, height=7, wrap="word", font=("Microsoft YaHei UI", 10), relief="flat", state="disabled")
        self.history_detail.pack(fill="both", expand=True, pady=(5, 8))
        self.history_stats = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.history_stats, style="Sub.TLabel", wraplength=950).pack(anchor="w")

    def _set_date(self, offset):
        self.date_var.set((zurich_today() + timedelta(days=offset)).isoformat())

    def _date(self):
        try:
            return date.fromisoformat(self.date_var.get().strip())
        except ValueError:
            messagebox.showerror("日期格式", "请按 YYYY-MM-DD 填写日期。", parent=self.root)
            return None

    def _models(self):
        chosen = [model for model, variable in self.model_vars.items() if variable.get()]
        if not chosen:
            messagebox.showerror("选择模型", "请至少选择一个天气模型。", parent=self.root)
            return None
        return ",".join(chosen)

    def _predict(self):
        selected, models = self._date(), self._models()
        if selected is None or models is None:
            return
        if selected < zurich_today():
            messagebox.showinfo("历史日期", "所选日期已过去，请使用‘回测历史日期’。", parent=self.root)
            return
        output = working_directory(BASE) / "results" / f"forecast_{selected.isoformat()}"
        self._start(["predict", "--date", selected.isoformat(), "--models", models, "--output", str(output)], output)

    def _history(self):
        selected, models = self._date(), self._models()
        if selected is None or models is None:
            return
        if selected >= zurich_today():
            messagebox.showinfo("回测日期", "历史回测请选择今天以前的日期。", parent=self.root)
            return
        output = working_directory(BASE) / "results" / f"backtest_{selected.isoformat()}"
        self._start(["backtest", "--dates", selected.isoformat(), "--models", models, "--source", "single-run", "--run-hour", "0", "--decision-hour", "12", "--output", str(output)], output)

    def _week(self):
        try:
            start = date.fromisoformat(self.week_start_var.get().strip())
            today = zurich_today()
            if start < today:
                raise ValueError("一周趋势请选择今天或未来的起始日期。")
            if start > today + timedelta(days=7):
                raise ValueError("起始日期请在未来7天内，以便覆盖完整的一周。")
        except ValueError as exc:
            messagebox.showerror("起始日期", str(exc), parent=self.root)
            return
        output = working_directory(BASE) / "results" / f"weekly_{start.isoformat()}"
        self._start(["--start-date", start.isoformat(), "--days", "7", "--output", str(output)], output, script_name="weekly_forecast.py")

    def _append(self, content):
        self.log.configure(state="normal")
        self.log.insert("end", content)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _run_buttons(self):
        return [getattr(self, name) for name in ("predict_button", "history_button", "week_button", "ensemble_button") if hasattr(self, name)]

    def _start(self, args, output, script_name="basel_sunset.py"):
        if self.running:
            return
        program = BASE / script_name
        if not getattr(sys, "frozen", False) and not program.exists():
            messagebox.showerror("文件缺失", f"找不到 {script_name}，请完整解压程序。", parent=self.root)
            return
        try:
            # Freeze the selected settings before the subprocess starts. Later
            # editor changes cannot alter this run's parameters.
            profile_path = output / "scoring_profile.json"
            save_profile_file(profile_path, getattr(self, "active_profile", default_profile()))
            args = [*args, "--profile-file", str(profile_path)]
        except (OSError, ValueError) as exc:
            messagebox.showerror("参数快照保存失败", str(exc), parent=self.root)
            return
        self.running = True
        self.run_script_name = script_name
        self.stop_requested.clear()
        self.last_output = output
        self.summary_before = self._summary_signature(output, "ensemble_summary.json" if script_name == "ensemble_forecast.py" else None)
        if script_name == "ensemble_forecast.py":
            self.ensemble_diagnostic, self.ensemble_prediction_id = None, None
            self.member_table.delete(*self.member_table.get_children())
            self.ensemble_summary_var.set("正在读取真实集合成员…")
            set_text(self.member_detail, "每个成员分别检查所需变量，再计算指数。")
        else:
            self.results = []
            self.result_ids = {}
            self.selected_result = None
            self._update_forecast_card(loading=True)
            self.table.delete(*self.table.get_children())
            self.model_table.delete(*self.model_table.get_children())
            set_text(self.ensemble_text, "正在获取所选模型的天气资料…")
            set_text(self.model_detail, "正在分析…")
        if script_name == "weekly_forecast.py":
            self.weekly_results, self.weekly_ids = [], {}
            self.weekly_table.delete(*self.weekly_table.get_children())
            set_text(self.weekly_detail, "正在依次读取7天的ECMWF天气资料…")
        self.folder_button.configure(state="disabled")
        for button in self._run_buttons():
            button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        if script_name == "ensemble_forecast.py":
            self.tabs.select(self.detail_tab)
            self.detail_sections.select(self.ensemble_tab)
        else:
            self.tabs.select(self.weekly_tab if script_name == "weekly_forecast.py" else self.forecast_tab)
        self.status_var.set("正在读取天气…")
        self._append("\n启动：" + " ".join(args) + "\n")
        threading.Thread(target=self._worker, args=(program, args, output), daemon=True).start()

    def _worker(self, program, args, output):
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"], env["PYTHONIOENCODING"] = "1", "utf-8"
            directory = working_directory(BASE)
            directory.mkdir(parents=True, exist_ok=True)
            process = subprocess.Popen(worker_command(program, args), cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            self.process = process
            if self.stop_requested.is_set():
                process.terminate()
            for line in process.stdout:
                self.events.put(("log", line))
            self.events.put(("done", process.wait(), output))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "log":
                    self._append(event[1])
                elif event[0] == "done":
                    self._finished(event[1], event[2])
                else:
                    self._append("运行失败：" + event[1] + "\n")
                    self._finished(1, self.last_output)
        except queue.Empty:
            pass
        self.root.after(120, self._poll_events)

    def _finished(self, code, output):
        self.running, self.process = False, None
        for button in self._run_buttons():
            button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        if output is not None and output.exists():
            self.folder_button.configure(state="normal")
            is_ensemble = getattr(self, "run_script_name", "") == "ensemble_forecast.py"
            if code != 0 and self._summary_signature(output, "ensemble_summary.json" if is_ensemble else None) == self.summary_before:
                self._append("本次没有写入新结果，未把旧结果显示为新预报。\n")
            else:
                try:
                    if is_ensemble:
                        self._show_ensemble(json.loads((output / "ensemble_summary.json").read_text(encoding="utf-8-sig")), save_new=True)
                    else:
                        self._show_results(load_summary(output), save_new=True)
                except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
                    self._append("读取或保存结果失败：" + str(exc) + "\n")
                    self.status_var.set("预报结果可能已生成，但读取或历史保存失败，请查看运行日志。")
                    return
        if code != 0 and getattr(self, "run_script_name", "") != "ensemble_forecast.py" and not self.results:
            self._update_forecast_card()
        self.status_var.set("已更新 · 结果已保存" if code == 0 else "本次未完整完成，请查看运行日志与可用模型。")

    def _show_results(self, results, save_new=False):
        self.results = results
        if not results:
            self._update_forecast_card()
        if hasattr(self, "result_list_box"):
            if len(results) > 1:
                self.result_list_box.pack(fill="x", after=self.hero, pady=(0, 10))
            else:
                self.result_list_box.pack_forget()
        self.table.delete(*self.table.get_children())
        for index, result in enumerate(results):
            if save_new:
                saved_at = datetime.now(timezone.utc)
                if result.get("source") == "forecast" and "lead_days" not in result:
                    result["lead_days"] = (date.fromisoformat(result["date"]) - saved_at.astimezone(ZoneInfo("Europe/Zurich")).date()).days
                    result["horizon_note"] = forecast_horizon_note(result["lead_days"])
                self.result_ids[index] = self.store.save_forecast(result, issued_at_utc=saved_at.isoformat())
            spread = "—" if result.get("model_min") is None else f"{display_score(result['model_min'])}–{display_score(result.get('model_max'))}"
            label = ("一周趋势 · " if result.get("forecast_role") == "weekly_trend" else "") + result.get("label", "")
            self.table.insert("", "end", iid=str(index), values=(result.get("date", ""), display_score(result.get("score")), spread, str(result.get("sunset_local", ""))[11:16], label))
        if results:
            self.table.selection_set("0")
            self.table.focus("0")
            self._select_result()
        if results and all(result.get("forecast_role") == "weekly_trend" for result in results):
            self.weekly_results = list(results)
            self.weekly_ids = dict(self.result_ids)
            self.weekly_table.delete(*self.weekly_table.get_children())
            for index, result in enumerate(results):
                lead = result.get("lead_days")
                use = "近程参考，需更新" if isinstance(lead, int) and lead <= 2 else "关注趋势变化" if isinstance(lead, int) and lead <= 4 else "远期候选日期"
                self.weekly_table.insert("", "end", iid=str(index), values=(result.get("date", ""), f"{lead}天" if lead is not None else "—", display_score(result.get("score")), str(result.get("sunset_local", ""))[11:16], use + " · " + result.get("label", "")))
            self.weekly_table.selection_set("0")
            self.weekly_table.focus("0")
            self._select_weekly_result()
        self.refresh_history()

    def _select_result(self, event=None):
        selection = self.table.selection()
        if not selection:
            return
        self.selected_result = self.results[int(selection[0])]
        result = self.selected_result
        if hasattr(self, "detail_sections"):
            self._set_timing_result(result)
        set_text(self.ensemble_text, compact_ensemble_text(result))
        self._update_forecast_card(result)
        self.model_table.configure(height=max(1, min(5, len(result.get("models", [])))))
        self.model_table.delete(*self.model_table.get_children())
        for i, model in enumerate(result.get("models", [])):
            explanation = explain_model(model, result)
            weather = explanation.get("weather_medians", {})
            values = []
            for key in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"):
                values.append("—" if weather.get(key) is None else f"{weather[key]:.0f}%")
            status = "资料不足" if model.get("score") is None else "部分资料" if model.get("status") == "partial" else "可用"
            self.model_table.insert("", "end", iid=str(i), values=(explanation.get("name", model_name(model.get("model", ""))), display_score(model.get("score")), *values, status))
        if result.get("models"):
            self.model_table.selection_set("0")
            self.model_table.focus("0")
            self._select_model()

    def _select_model(self, event=None):
        if not self.table.selection() or not self.model_table.selection():
            return
        # The weekly tab can change the DIY preview target. The short-term
        # model table must still resolve its own date independently.
        result = self.results[int(self.table.selection()[0])]
        self.selected_result = result
        model = result["models"][int(self.model_table.selection()[0])]
        set_text(self.model_detail, model_detail_text(model, result))
        if hasattr(self, "detail_sections"):
            self._set_timing_result(result, model.get("model"))

    def _select_weekly_result(self, event=None):
        selection = self.weekly_table.selection()
        if not selection:
            return
        result = self.weekly_results[int(selection[0])]
        self.selected_result = result
        models = result.get("models") or []
        text = model_detail_text(models[0], result) if models else result.get("horizon_note", "本日资料不足，无法计算趋势指数。")
        set_text(self.weekly_detail, text)
        if hasattr(self, "detail_sections"):
            self._set_timing_result(result, models[0].get("model") if models else None)

    def _feedback_for_weekly(self):
        selection = self.weekly_table.selection()
        if not selection:
            messagebox.showinfo("选择日期", "请先获取一周趋势并选择一天。", parent=self.root)
            return
        prediction_id = self.weekly_ids.get(int(selection[0]))
        if prediction_id:
            self._choose_prediction(prediction_id)
            self.tabs.select(self.feedback_tab)

    def refresh_history(self):
        previous = self.feedback_prediction_var.get() if hasattr(self, "feedback_prediction_var") else ""
        records = self.store.list_history()
        self.history_table.delete(*self.history_table.get_children())
        self.history_rows = {}
        for i, row in enumerate(records):
            key = str(i)
            self.history_rows[key] = row
            scores = row.get("model_scores", {})
            profile_name = (row.get("scoring_profile_name") or "原始默认/旧记录") if row.get("prediction_id") else "无预测方案"
            self.history_table.insert("", "end", iid=key, values=(row.get("date", ""), display_score(row.get("score")), *[display_score(scores.get(model)) for model in MODEL_IDS], profile_name, observation_label(row), timing_label(row)))
        self.prediction_choices = {"不关联预报 · 仅记录实况": None}
        predictions = self.store.list_predictions()
        # Display readable record numbers that remain stable when newer
        # forecasts are saved, including imports of older forecast dates.
        record_numbers = {row["prediction_id"]: index for index, row in enumerate(
            sorted(predictions, key=lambda item: (item.get("created_at_utc") or "", item["prediction_id"])), 1)}
        for row in predictions:
            record_number = record_numbers[row["prediction_id"]]
            profile_name = row.get("scoring_profile_name") or "原始默认"
            label = f"{row['date']} · {local_stamp(row.get('issued_at_utc'))} · 指数{display_score(row.get('score'))} · {profile_name} · {timing_label(row)} · 记录{record_number}"
            self.prediction_choices[label] = row["prediction_id"]
        self.prediction_combo.configure(values=list(self.prediction_choices))
        if previous in self.prediction_choices:
            self.feedback_prediction_var.set(previous)
        elif self.prediction_choices:
            self.feedback_prediction_var.set(next(iter(self.prediction_choices)))
        feedback_count = sum(row.get("feedback_count", 0) for row in records)
        self.history_stats.set(f"已保存{len(self.prediction_choices)-1}份预报，{feedback_count}条反馈（含修正记录）。未观察的日期不会计为‘无晚霞’；回测与导入记录单独标识。")

    def _feedback_for_active(self):
        selected = self.table.selection()
        if not selected:
            messagebox.showinfo("选择预报", "请先获取或导入一份预报。", parent=self.root)
            return
        prediction_id = self.result_ids.get(int(selected[0]))
        if prediction_id:
            self._choose_prediction(prediction_id)
            self.tabs.select(self.feedback_tab)

    def _choose_prediction(self, prediction_id):
        for label, value in self.prediction_choices.items():
            if value == prediction_id:
                self.feedback_prediction_var.set(label)
                self._prediction_choice_changed()
                return

    def _prediction_choice_changed(self, event=None):
        prediction_id = self.prediction_choices.get(self.feedback_prediction_var.get())
        self.feedback_supersedes_id = None
        self.observed_var.set("请选择观察状态")
        self.quality_var.set("")
        self.observed_time_var.set("")
        for variable in (self.onset_var, self.peak_var, self.end_var, self.colors_var):
            variable.set("")
        self.sky_type_var.set("不确定")
        self.location_var.set("Basel")
        self.direction_var.set("不确定")
        self.feedback_notes.delete("1.0", "end")
        if prediction_id:
            row = self.store.get_prediction(prediction_id)
            self.feedback_date_var.set(row["date"])
            observation = row.get("observation")
            if observation:
                self._fill_observation(observation)
        self._observed_changed()
        self.feedback_status.set("可填写观察；再次保存修正会保留以前的反馈。")

    def _fill_observation(self, observation):
        def editable_time(value):
            if not value:
                return ""
            # Keep an explicit DST offset on reopening, including the repeated
            # autumn hour. Dropping it would turn valid stored evidence into
            # an ambiguous wall time when the user saves a revision.
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            precision = "microseconds" if parsed.microsecond else "seconds" if parsed.second else "minutes"
            return parsed.timetz().isoformat(timespec=precision)

        self.feedback_supersedes_id = observation.get("feedback_id")
        self.feedback_date_var.set(observation.get("date", self.feedback_date_var.get()))
        self.observed_var.set(OBSERVED_YES if observation.get("observed") else OBSERVED_NO)
        self.quality_var.set(QUALITY_NAMES.get(observation.get("quality"), ""))
        value = observation.get("observed_at_local")
        self.observed_time_var.set(editable_time(value))
        details = observation.get("timing_details") or {}
        for key, variable in (("onset_local", self.onset_var), ("peak_local", self.peak_var), ("end_local", self.end_var)):
            variable.set(editable_time(details.get(key)))
        self.colors_var.set(details.get("colors", ""))
        self.sky_type_var.set(next((label for label, key in SKY_TYPES.items() if key == details.get("sky_type", "unknown")), "不确定"))
        self.location_var.set(observation.get("location", "Basel"))
        self.direction_var.set(observation.get("view_direction", "不确定"))
        self.feedback_notes.delete("1.0", "end")
        self.feedback_notes.insert("1.0", observation.get("notes", ""))

    def _observed_changed(self, event=None):
        observed = self.observed_var.get() == OBSERVED_YES
        self.quality_combo.configure(state="readonly" if observed else "disabled")
        self.observed_time_entry.configure(state="normal" if observed else "disabled")
        for widget in self.feedback_timing_entries.values():
            widget.configure(state="normal" if observed else "disabled")
        self.colors_entry.configure(state="normal" if observed else "disabled")
        self.sky_type_combo.configure(state="readonly" if observed else "disabled")
        if not observed:
            self.quality_var.set("")
            self.observed_time_var.set("")
            for variable in (self.onset_var, self.peak_var, self.end_var, self.colors_var):
                variable.set("")
            self.sky_type_var.set("不确定")

    def _clear_feedback(self):
        self.feedback_prediction_var.set("不关联预报 · 仅记录实况")
        self.feedback_date_var.set(zurich_today().isoformat())
        self._prediction_choice_changed()
        self.feedback_status.set("请填写一条新的观察。")

    def _save_feedback(self):
        try:
            day = date.fromisoformat(self.feedback_date_var.get().strip())
            if day > zurich_today():
                raise ValueError("未来日期尚未发生，请观察后再记录。")
            state = self.observed_var.get()
            if state not in (OBSERVED_YES, OBSERVED_NO):
                raise ValueError("请选择是否实际观察。")
            observed = state == OBSERVED_YES
            if observed and self.quality_var.get() not in QUALITY_NAMES.values():
                raise ValueError("请评价实际看到的晚霞，或选择‘没有观察 / 无法判断’。")
            quality = next((k for k, v in QUALITY_NAMES.items() if v == self.quality_var.get()), None) if observed else None
            prediction_id = self.prediction_choices.get(self.feedback_prediction_var.get())
            if prediction_id and self.store.get_prediction(prediction_id)["date"] != day.isoformat():
                raise ValueError("观察日期应与关联的预报日期一致；也可选择不关联预报。")
            def local_time_text(value):
                raw = value.strip()
                if not raw:
                    return None
                try:
                    parsed = datetime.fromisoformat(raw if "T" in raw else day.isoformat() + "T" + raw)
                except ValueError as exc:
                    raise ValueError("实际时间请填HH:MM、HH:MM+02:00或完整ISO时间；未知时留空。") from exc
                # Preserve naive wall time so the store can reject a DST gap
                # or ambiguity. Explicit offsets remain explicit evidence.
                return parsed.isoformat()

            moment = local_time_text(self.observed_time_var.get()) if observed else None
            details = {}
            if observed:
                for key, variable in (("onset_local", self.onset_var), ("peak_local", self.peak_var), ("end_local", self.end_var)):
                    value = local_time_text(variable.get())
                    if value:
                        details[key] = value
                if self.sky_type_var.get() not in SKY_TYPES:
                    raise ValueError("请选择天空类型；不确定时可选‘不确定’。")
                details.update({"colors": self.colors_var.get().strip(), "sky_type": SKY_TYPES[self.sky_type_var.get()]})
            feedback_id = self.store.save_feedback(prediction_id=prediction_id, date=day.isoformat(), quality=quality, observed=observed, observed_at_local=moment, location=self.location_var.get().strip(), view_direction=self.direction_var.get(), notes=self.feedback_notes.get("1.0", "end").strip(), supersedes_id=self.feedback_supersedes_id, timing_details=details)
            self.feedback_supersedes_id = feedback_id
            self.refresh_history()
            self.feedback_status.set(f"已保存 {day.isoformat()}：{QUALITY_NAMES[quality] if observed else '未观察 / 无法判断'}。可在‘历史记录’中查看或导出。")
            self.status_var.set("观察反馈已保存。")
        except Exception as exc:
            messagebox.showerror("反馈未保存", str(exc), parent=self.root)

    def _history_selected(self, event=None):
        selection = self.history_table.selection()
        if not selection:
            return
        row = self.history_rows[selection[0]]
        lines = [f"{row['date']} · {timing_label(row)}", f"保存时刻：{local_stamp(row.get('issued_at_utc'))}", f"综合指数：{display_score(row.get('score'))}"]
        if row.get("forecast_role") == "weekly_trend":
            lines.extend([f"原预报提前量：{row.get('lead_days', '—')}天", row.get("horizon_note") or ""])
        if row.get("forecast_role") == "ensemble_diagnostic":
            diagnostic = (row.get("snapshot") or {}).get("ensemble_diagnostic") or {}
            q = diagnostic.get("quantiles") or {}
            lines.extend([f"集合：{diagnostic.get('provider_name', '')}；有效成员 {diagnostic.get('n_valid', 0)}/{diagnostic.get('n_requested', '—')}",
                          f"成员分位数 P10/P50/P90：{display_score(q.get('p10'))} / {display_score(q.get('p50'))} / {display_score(q.get('p90'))}",
                          "这些是天气条件指数的分布，不是晚霞概率；综合栏在此记录中为成员中位数。"])
            lines.extend(str(item) for item in diagnostic.get("warnings", []))
        lines.extend(f"{model_name(model)}：{display_score(score)}" for model, score in row.get("model_scores", {}).items())
        lines.extend([f"\n实际观察：{observation_label(row)}", f"位置：{row.get('location', '')}；方向：{row.get('view_direction', '')}", f"备注：{row.get('notes', '')}", f"反馈记录数：{row.get('feedback_count', 0)}"])
        lines.append(observation_timing_text(row.get("observation")))
        if row.get("prediction_id"):
            revisions = self.store.list_feedback(prediction_id=row["prediction_id"])
        else:
            revisions = [item for item in self.store.list_feedback(date=row["date"]) if item.get("prediction_id") is None]
        if revisions:
            lines.append("\n历次反馈（最近在前，修正前的记录仍保留）：")
            for observation in revisions:
                label = QUALITY_NAMES.get(observation.get("quality"), "尚未评级") if observation.get("observed") else "未观察 / 无法判断"
                lines.extend([f"{local_stamp(observation.get('created_at_utc'))} · {label}", f"观察时间：{local_stamp(observation.get('observed_at_local'))}；{observation.get('location', '')}；{observation.get('view_direction', '')}", observation.get("notes", "")])
                lines.append(observation_timing_text(observation))
        set_text(self.history_detail, "\n".join(lines))

    def _history_to_feedback(self):
        selection = self.history_table.selection()
        if not selection:
            messagebox.showinfo("选择记录", "请先选择一条历史记录。", parent=self.root)
            return
        row = self.history_rows[selection[0]]
        if row.get("prediction_id"):
            self._choose_prediction(row["prediction_id"])
            full = self.store.get_prediction(row["prediction_id"])
            if full and full.get("snapshot"):
                if full["snapshot"].get("forecast_role") == "ensemble_diagnostic":
                    self.ensemble_prediction_id = row["prediction_id"]
                    self._show_ensemble(full["snapshot"]["ensemble_diagnostic"], save_new=False)
                else:
                    self.result_ids = {0: row["prediction_id"]}
                    self._show_results([full["snapshot"]], save_new=False)
        else:
            self._clear_feedback()
            if row.get("observation"):
                self._fill_observation(row["observation"])
                self._observed_changed()
        self.tabs.select(self.feedback_tab)

    def _export_history(self):
        destination = filedialog.asksaveasfilename(parent=self.root, title="导出预报与观察记录", defaultextension=".csv", initialfile=f"Basel_Sunset_History_{zurich_today().isoformat()}.csv", filetypes=[("CSV表格", "*.csv")])
        if destination:
            try:
                self.store.export_csv(destination)
                messagebox.showinfo("导出完成", f"记录已导出至：\n{destination}", parent=self.root)
            except Exception as exc:
                messagebox.showerror("导出失败", str(exc), parent=self.root)

    def _import_predictions(self):
        filename = filedialog.askopenfilename(parent=self.root, title="选择以前保存的summary.json或单日JSON", filetypes=[("预报JSON", "*.json")])
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8-sig"))
            rows = data.get("results", [data]) if isinstance(data, dict) else data
            if not isinstance(rows, list):
                raise ValueError("文件中没有可读取的预报。")
            stamp = data.get("generated_at_utc") if isinstance(data, dict) else None
            imported = 0
            for result in rows:
                if not isinstance(result, dict) or not result.get("date") or "models" not in result:
                    continue
                self.store.save_forecast(result, issued_at_utc=stamp, import_kind="archival_import")
                imported += 1
            self.refresh_history()
            messagebox.showinfo("导入完成", f"已读取{imported}条预报。导入记录的保存时刻未经核验，已单独标记。", parent=self.root)
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc), parent=self.root)

    def _open_history_folder(self):
        try:
            open_folder(Path(self.store.path).parent)
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    @staticmethod
    def _summary_signature(output, filename=None):
        for filename in (filename,) if filename else ("summary.json", "summary.csv"):
            try:
                info = (output / filename).stat()
                return filename, info.st_mtime_ns, info.st_size
            except OSError:
                continue
        return None

    def _stop(self):
        self.stop_requested.set()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self._append("已请求停止，已完成的记录仍保留。\n")
            self.status_var.set("正在停止…")

    def _open_results(self):
        if self.last_output and self.last_output.exists():
            try:
                open_folder(self.last_output)
            except OSError as exc:
                messagebox.showerror("打开失败", str(exc), parent=self.root)

    def _close(self):
        if self.running:
            if not messagebox.askyesno("仍在运行", "停止本次任务并关闭窗口？", parent=self.root):
                return
            self._stop()
        try:
            self.store.close()
        finally:
            self.root.destroy()


def main():
    root = tk.Tk()
    try:
        SunsetApp(root)
    except Exception as exc:
        root.withdraw()
        messagebox.showerror("无法启动", str(exc), parent=root)
        root.destroy()
        raise SystemExit(1)
    root.mainloop()


if __name__ == "__main__":
    main()
