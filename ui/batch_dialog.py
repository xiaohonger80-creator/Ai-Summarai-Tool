import gc
from pathlib import Path
from typing import List
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QFileDialog, QLabel, QLineEdit,
    QProgressBar, QComboBox, QMessageBox
)
from core.database import Database, DB_PATH
from core.long_video_engine import LongVideoStreamEngine
from core.media_engine import MediaEngine
from core.ocr_scanner import SubtitleOCRScanner
from core.transcriber import SpeechTranscriber
from core.translator import ZHtoKHTranslator
from core.tts_engine import KhmerTTSEngine
from core.srt_handler import SRTHandler
from ui.i18n import tr


class BatchDubbingWorker(QThread):
    row_status = Signal(int, str)          # (row_index, status_text)
    overall_progress = Signal(int, str)    # (percent, status_message)
    finished_batch = Signal(int, int)      # (success_count, total_count)

    def __init__(
        self,
        video_paths: List[str],
        out_dir: str,
        extract_mode: str,
        bgm_volume: float,
        db_path: Path,
    ):
        super().__init__()
        self.video_paths = video_paths
        self.out_dir = Path(out_dir)
        self.extract_mode = extract_mode
        self.bgm_volume = bgm_volume
        self.db_path = db_path
        self._stop_requested = False

    def request_stop(self):
        self._stop_requested = True

    def run(self):
        db = Database(self.db_path)
        asr_mode = int(db.get_setting("asr_mode", "0"))
        api_url = db.get_setting("api_url", "google-free")
        api_key = db.get_setting("api_key", "")
        model = db.get_setting("model", "google-free")
        voice_label = db.get_setting("kh_voice_label", "Female (Sreymom)")
        default_voice = KhmerTTSEngine.VOICES.get(voice_label, "km-KH-SreymomNeural")
        crop_y = int(db.get_setting("ocr_y_pct", "72")) / 100.0
        crop_h = int(db.get_setting("ocr_h_pct", "28")) / 100.0

        tts = KhmerTTSEngine()

        total = len(self.video_paths)
        ok_count = 0

        for idx, vpath in enumerate(self.video_paths):
            if self._stop_requested:
                self.row_status.emit(idx, "⏹ Stopped")
                continue

            vfile = Path(vpath)
            base_pct = int((idx / max(1, total)) * 100)

            try:
                # Full 5-Team Connected Built-In AI Relay per video (with CPU rest between teams!)
                from core.ai_relay_orchestrator import TranslationExpertsCouncil, UnifiedAIRelayHub
                from core.dubbing_fitter import DubbingFitter, STTVerifier
                from core.translators.multi_pass_translator import MultiPassKhmerTranslator
                from core.translator import strip_chinese_from_khmer
                import threading as _bth

                self.row_status.emit(idx, "1/5 🎧 5 Audio Listeners...")
                self.overall_progress.emit(base_pct + 4, f"[{idx+1}/{total}] Scanning (5 Audio AI): {vfile.name}")
                proj_id = db.create_project(vfile.stem, str(vfile), self.extract_mode)
                work_dir = Path(f"data/workspace/proj_{proj_id}")
                work_dir.mkdir(parents=True, exist_ok=True)
                v_dur_s = MediaEngine.get_duration_ms(str(vfile)) / 1000.0
                b_hub = UnifiedAIRelayHub.for_project(work_dir, video_path=str(vfile), duration_sec=v_dur_s)

                whisper_mdl = "small" if asr_mode == 1 else ("tiny" if asr_mode == 2 else "base")
                items, _s_ho = b_hub.run_scan_stage(
                    video_path=str(vfile),
                    extract_mode=self.extract_mode,
                    whisper_model=whisper_mdl,
                    api_url=api_url,
                    crop_y=crop_y,
                    crop_h=crop_h,
                )

                if not items:
                    self.row_status.emit(idx, "⚠ No speech/text found")
                    continue

                db.insert_segments(proj_id, items)
                db.clean_noise_segments(proj_id)
                db.fix_all_overlaps(proj_id)

                if self._stop_requested:
                    self.row_status.emit(idx, "⏹ Stopped")
                    continue

                # 2. Team 2: 5 Movie Story Descriptors -> Blackboard + CPU Rest
                self.row_status.emit(idx, "2/5 🎬 5 Story Descriptors...")
                self.overall_progress.emit(base_pct + 8, f"[{idx+1}/{total}] Describing Movie (5 Story AI): {vfile.name}")
                saved_segs = db.get_segments(proj_id)
                b_glossary = db.get_glossary()
                b_hub.run_story_stage(
                    saved_segs,
                    db_glossary=b_glossary,
                    api_url=api_url,
                    model=model,
                )

                if self._stop_requested:
                    self.row_status.emit(idx, "⏹ Stopped")
                    continue

                # 3. Team 3: 5 ZH->KH Translation Experts (using Team 2 Story + Glossary) -> CPU Rest
                self.row_status.emit(idx, f"3/5 🗣️ 5 Translators ({len(saved_segs)} lines)...")
                self.overall_progress.emit(base_pct + 12, f"[{idx+1}/{total}] Translating (5 Experts): {vfile.name}")
                tr_map, _tr_st, _tr_ho = b_hub.run_translate_stage(
                    saved_segs,
                    db_glossary=b_glossary,
                    dub_style="literal",
                    api_url=api_url,
                    model=model,
                )
                if isinstance(tr_map, dict):
                    for seg_id, kh_text in tr_map.items():
                        ck = strip_chinese_from_khmer(kh_text) if kh_text else ""
                        if ck:
                            db.update_segment(seg_id, kh_text=ck, status="Ready")

                # 3b. 5 QA Inspectors (1 & 2): Zero-Skip Translation Audit & Khmer Text Rescue
                if not self._stop_requested:
                    b_hub.run_qa_translation_stage(
                        db.get_segments(proj_id),
                        db_glossary=b_glossary,
                        api_url=api_url,
                        model=model,
                        on_row_fixed=lambda sid, ck: db.update_segment(sid, kh_text=ck, status="Ready"),
                    )
                    db.recompute_segment_timing_gaps(proj_id)

                if self._stop_requested:
                    self.row_status.emit(idx, "⏹ Stopped")
                    continue

                # 4. Team 4: 5 Khmer Voice AI (Strictly Male/Female 2 Voices + Dedup + Cache) -> CPU Rest
                self.row_status.emit(idx, "4/5 🎙️ 5 Voice AI (2 Voices)...")
                self.overall_progress.emit(base_pct + 16, f"[{idx+1}/{total}] Dubbing (5 Voice AI): {vfile.name}")
                clip_dir = work_dir / "tts"
                clip_dir.mkdir(parents=True, exist_ok=True)
                b_clean_url, b_clean_model = TranslationExpertsCouncil.sanitize_builtin_ai_route(api_url, model)
                b_helper_tr = ZHtoKHTranslator(
                    api_key="",
                    base_url=b_clean_url,
                    model=b_clean_model,
                    glossary=b_glossary,
                    story_analysis=dict(b_hub.ctx.story_analysis),
                )
                b_fitter = DubbingFitter(
                    tts_engine=tts,
                    verifier=STTVerifier(backend="auto", api_key=""),
                    translator_helper=MultiPassKhmerTranslator(
                        legacy_translator=b_helper_tr,
                        glossary=b_glossary,
                    ),
                )
                b_tasks = []
                for seg in db.get_segments(proj_id):
                    spoken_txt = (seg.get("kh_text") or "").strip() or (seg.get("zh_text") or "").strip()
                    if not spoken_txt:
                        continue
                    seg_b = dict(seg)
                    if not (seg_b.get("kh_text") or "").strip():
                        seg_b["kh_text"] = spoken_txt
                    b_tasks.append({
                        "seg": seg_b,
                        "voice_key": seg.get("voice_override") or "",
                        "out_wav": str(clip_dir / f"seg_{seg['id']}.wav"),
                        "db": db,
                        "speed_mult": 1.0,
                    })

                b_lock = _bth.Lock()

                def _on_b_voice_done(t_info, f_res, _d, _t):
                    cp = t_info["out_wav"]
                    if Path(cp).exists() and Path(cp).stat().st_size > 256:
                        seg_b = t_info["seg"]
                        with b_lock:
                            db.update_segment(
                                seg_b["id"],
                                tts_audio_path=cp,
                                status="Voiced",
                                final_start_ms=int((f_res or {}).get("final_start_ms", seg_b.get("start_ms", 0))),
                                final_end_ms=int((f_res or {}).get("final_end_ms", seg_b.get("end_ms", 0))),
                                stretch_ratio=float((f_res or {}).get("stretch_ratio", 1.0)),
                            )

                b_hub.run_voice_stage(
                    b_tasks,
                    fitter=b_fitter,
                    tts_engine=tts,
                    default_voice=default_voice,
                    on_item_done=_on_b_voice_done,
                )

                # 4b. 5 QA Inspectors (3-5): Verify Every Row Has Voice + Original-vs-Dubbed Timing Sync!
                if not self._stop_requested:
                    b_hub.run_qa_voice_sync_stage(
                        db.get_segments(proj_id),
                        video_path=str(vfile),
                        clip_dir=clip_dir,
                        fitter=b_fitter,
                        tts_engine=tts,
                        default_voice=default_voice,
                        db=db,
                        speed_mult=1.0,
                        on_row_updated=lambda sid, upd: db.update_segment(sid, **upd),
                    )

                if self._stop_requested:
                    self.row_status.emit(idx, "⏹ Stopped")
                    continue

                # 5. Team 5: Export Video (Streaming NumPy Mix) + Khmer SRT
                self.row_status.emit(idx, "5/5 🚀 Exporting MP4 + SRT...")
                self.overall_progress.emit(base_pct + 20, f"[{idx+1}/{total}] Exporting: {vfile.name}")
                self.out_dir.mkdir(parents=True, exist_ok=True)
                safe_batch_stem = "".join(c for c in vfile.stem if c.isalnum() or c in ("-", "_", " ")).strip()
                safe_batch_stem = " ".join(safe_batch_stem.split())[:80].strip() or f"video_{idx + 1:02d}"
                out_mp4 = str(self.out_dir / f"{safe_batch_stem}_KH.mp4")
                out_srt = str(self.out_dir / f"{safe_batch_stem}_KH.srt")

                final_segs = db.get_segments(proj_id)
                t_exp = b_hub.relay.mark_working("render_team")
                MediaEngine.render_final_video(
                    str(vfile), final_segs, out_mp4, bgm_volume=self.bgm_volume
                )
                SRTHandler.export_srt(final_segs, out_srt, mode="kh")
                exp_ho = b_hub.relay.rest_and_handoff(
                    "render_team",
                    to_stage="done",
                    started_at=t_exp,
                    payload={"out_mp4": out_mp4, "out_srt": out_srt, "segments": len(final_segs)},
                )
                b_hub.ctx.render_stats = {"out_mp4": out_mp4, "out_srt": out_srt, "segments": len(final_segs)}
                b_hub.ctx.record_handoff(exp_ho)
                b_hub.ctx.save()

                ok_count += 1
                self.row_status.emit(idx, "✅ Done")

            except Exception as e:
                self.row_status.emit(idx, f"❌ Error: {str(e)[:35]}")

            # Free memory after each video to keep low-spec laptops smooth
            gc.collect()

        self.overall_progress.emit(100, "Finished")
        self.finished_batch.emit(ok_count, total)


class BatchDubbingDialog(QDialog):
    MAX_VIDEOS = 50

    def __init__(self, db: Database, lang: str = "en", bgm_volume: float = 0.25, parent=None):
        super().__init__(parent)
        self.db = db
        self.lang = lang
        self.bgm_volume = bgm_volume
        self.video_paths: List[str] = []
        self.worker = None

        self.setWindowTitle(tr(lang, "batch_title"))
        self.resize(760, 480)
        self._build_ui()

    def _build_ui(self):
        L = self.lang
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        # Top Controls: Add Videos + Mode + Clear
        top = QHBoxLayout()
        self.btn_add = QPushButton(tr(L, "batch_add"))
        self.btn_add.setObjectName("PrimaryBtn")
        self.btn_add.clicked.connect(self._add_videos)

        self.mode_combo = QComboBox()
        self.mode_combo.addItems([tr(L, "mode_voice"), tr(L, "mode_ocr")])

        self.btn_clear = QPushButton(tr(L, "batch_clear"))
        self.btn_clear.clicked.connect(self._clear_list)

        top.addWidget(self.btn_add)
        top.addWidget(self.mode_combo)
        top.addStretch()
        top.addWidget(self.btn_clear)
        layout.addLayout(top)

        # Video Queue Table
        self.table = QTableWidget(0, 3)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setHorizontalHeaderLabels([
            "#", tr(L, "batch_col_file"), tr(L, "batch_col_status")
        ])
        self.table.setColumnWidth(0, 45)
        self.table.setColumnWidth(2, 220)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        layout.addWidget(self.table, 1)

        # Output Folder Selector
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel(tr(L, "batch_folder")))
        default_out = self.db.get_setting("batch_out_dir", str(Path.home() / "Videos" / "KH_Dubbed"))
        self.out_dir_input = QLineEdit(default_out)
        btn_browse = QPushButton(tr(L, "batch_browse"))
        btn_browse.clicked.connect(self._browse_folder)
        folder_row.addWidget(self.out_dir_input, 1)
        folder_row.addWidget(btn_browse)
        layout.addLayout(folder_row)

        # Progress & Start/Stop Footer
        bottom = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("StatusLbl")
        self.pbar = QProgressBar()
        self.pbar.setFixedWidth(180)

        self.btn_stop = QPushButton(tr(L, "batch_stop"))
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_batch)

        self.btn_start = QPushButton(tr(L, "batch_start"))
        self.btn_start.setObjectName("SuccessBtn")
        self.btn_start.clicked.connect(self._start_batch)

        bottom.addWidget(self.lbl_status, 1)
        bottom.addWidget(self.pbar)
        bottom.addWidget(self.btn_stop)
        bottom.addWidget(self.btn_start)
        layout.addLayout(bottom)

    def _add_videos(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, tr(self.lang, "batch_add"), "", "Videos (*.mp4 *.mkv *.mov *.avi)"
        )
        if not files:
            return

        remaining = self.MAX_VIDEOS - len(self.video_paths)
        if remaining <= 0 or len(files) > remaining:
            QMessageBox.information(self, tr(self.lang, "batch_title"), tr(self.lang, "batch_limit_warn"))

        for f in files[:max(0, remaining)]:
            if f not in self.video_paths:
                self.video_paths.append(f)

        self._refresh_table()

    def _clear_list(self):
        if self.worker and self.worker.isRunning():
            return
        self.video_paths.clear()
        self._refresh_table()

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr(self.lang, "batch_browse"), self.out_dir_input.text())
        if folder:
            self.out_dir_input.setText(folder)
            self.db.set_setting("batch_out_dir", folder)

    def _refresh_table(self):
        self.table.setRowCount(len(self.video_paths))
        for i, path in enumerate(self.video_paths):
            num = QTableWidgetItem(str(i + 1))
            num.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 0, num)
            self.table.setItem(i, 1, QTableWidgetItem(Path(path).name))
            self.table.setItem(i, 2, QTableWidgetItem("⏳ Waiting"))

    def _start_batch(self):
        if not self.video_paths:
            return
        out_dir = self.out_dir_input.text().strip()
        self.db.set_setting("batch_out_dir", out_dir)

        mode = "voice" if self.mode_combo.currentIndex() == 0 else "ocr"
        self.btn_start.setEnabled(False)
        self.btn_add.setEnabled(False)
        self.btn_clear.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.pbar.setValue(0)

        self.worker = BatchDubbingWorker(
            self.video_paths, out_dir, mode, self.bgm_volume, DB_PATH
        )
        self.worker.row_status.connect(lambda r, st: self.table.setItem(r, 2, QTableWidgetItem(st)))
        self.worker.overall_progress.connect(lambda pct, msg: (self.pbar.setValue(pct), self.lbl_status.setText(msg)))
        self.worker.finished_batch.connect(self._on_batch_done)
        self.worker.start()

    def _stop_batch(self):
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            self.btn_stop.setEnabled(False)
            self.lbl_status.setText("Stopping after current step...")

    def _on_batch_done(self, ok_count: int, total: int):
        self.btn_start.setEnabled(True)
        self.btn_add.setEnabled(True)
        self.btn_clear.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText(tr(self.lang, "batch_done", ok=ok_count, total=total))
