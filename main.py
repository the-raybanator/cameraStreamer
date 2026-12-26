import ctypes
import glob
import os
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk
from datetime import datetime
import numpy as np
from scipy import signal
from scipy.io import wavfile
import sounddevice as sd
import soundfile as sf
import sys

DCC_EXE = r"C:\Program Files (x86)\digiCamControl\CameraControl.exe"
DCC_REMOTE_CMD = r"C:\Program Files (x86)\digiCamControl\CameraControlRemoteCmd.exe"
DCC_SESSION_DIR = os.path.join(os.path.expanduser("~"), "Pictures", "digiCamControl", "Session1")

EXCLUDED_AUDIO_KEYWORDS = (
    "microsoft sound mapper",
    "primary sound capture",
    "pc speaker",
    "stereo mix",
    "what u hear",
    "wave out mix",
    "loopback",
    "speakers (",
    "headphones (",
)

COLOR_ERROR = "#ff5c5c"
COLOR_WORKING = "#ffd60a"  # yellow
COLOR_SUCCESS = "#32ff32"  # lime green

user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
SW_RESTORE = 9
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040

def is_real_mic(dev):
    if dev.get("max_input_channels", 0) <= 0:
        return False
    if dev.get("max_output_channels", 0) > 0:
        return False
    low_name = dev["name"].strip().lower()
    return not any(bad in low_name for bad in EXCLUDED_AUDIO_KEYWORDS)

def get_clean_input_devices():
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    preferred_apis = ["MME", "Windows WASAPI", "Windows DirectSound"]
    seen_names = set()
    clean_map = {}

    for api_name in preferred_apis:
        for idx, dev in enumerate(devices):
            if not is_real_mic(dev):
                continue
            if hostapis[dev["hostapi"]]["name"] != api_name:
                continue

            name = dev["name"].strip()
            norm_key = name.lower()
            if norm_key not in seen_names:
                seen_names.add(norm_key)
                clean_map[name] = idx

    for idx, dev in enumerate(devices):
        if not is_real_mic(dev):
            continue
        name = dev["name"].strip()
        norm_key = name.lower()
        if norm_key not in seen_names:
            seen_names.add(norm_key)
            clean_map[name] = idx

    return clean_map


SAMPLE_RATE = 48000
SYNC_SR = 8000
FALLBACK_OFFSET_SEC = 0.2


def _get_speech_envelope(input_path):
    temp_wav = input_path + ".8k.tmp.wav"
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", input_path,
                "-vn", "-ac", "1", "-ar", str(SYNC_SR),
                "-af", "highpass=f=300,lowpass=f=3000",
                temp_wav,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
            check=True,
        )
        _, data = wavfile.read(temp_wav)
        data = np.abs(data.astype(np.float32))
        # Smooth into a 25ms speech-rhythm envelope so room echo & phase differences don't matter
        win = int(SYNC_SR * 0.025)
        envelope = np.convolve(data, np.ones(win) / win, mode="same")
        envelope -= np.mean(envelope)
        std = np.std(envelope)
        return envelope / std if std > 1e-6 else None
    finally:
        if os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except OSError:
                pass


def compute_speech_offset(mov_path, lav_wav_path):
    """Finds exact USB trigger offset (clamped strictly to 0.0s - 0.8s) using speech rhythm."""
    try:
        cam_env = _get_speech_envelope(mov_path)
        lav_env = _get_speech_envelope(lav_wav_path)
        if cam_env is None or lav_env is None:
            return FALLBACK_OFFSET_SEC

        corr = signal.correlate(lav_env, cam_env, mode="full", method="fft")
        lags = signal.correlation_lags(len(lav_env), len(cam_env), mode="full")

        # Strictly search only realistic USB trigger delays (0.0s to +0.8s)
        valid_mask = (lags >= 0) & (lags <= int(0.8 * SYNC_SR))
        valid_lags = lags[valid_mask]
        valid_corr = corr[valid_mask]

        best_lag = valid_lags[np.argmax(valid_corr)]
        return float(best_lag / SYNC_SR)
    
    except Exception:
        return FALLBACK_OFFSET_SEC


def stitch_av_and_cleanup(mov_path, lav_wav_path, output_mp4_path):
    offset_sec = compute_speech_offset(mov_path, lav_wav_path)
    cmd = [
        "ffmpeg", "-y",
        "-i", mov_path,
        "-ss", f"{offset_sec:.4f}",
        "-i", lav_wav_path,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        output_mp4_path,
    ]
    subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=0x08000000,
        check=True,
    )

    if os.path.exists(output_mp4_path) and os.path.getsize(output_mp4_path) > 0:
        for raw_file in (mov_path, lav_wav_path):
            try:
                if os.path.exists(raw_file):
                    os.remove(raw_file)
            except Exception:
                pass


def get_next_trial_path(target_dir):
    """Returns 'Trial 01 - Part 01.mp4', 'Trial 02 - Part 01.mp4', etc., based on folder name & file count."""
    part_label = os.path.basename(target_dir)  # Already formatted as 2 digits (e.g., "01")
    existing_files = [
        f for f in os.listdir(target_dir)
        if os.path.isfile(os.path.join(target_dir, f))
        and not f.startswith("_tmp_")
        and ".tmp." not in f
    ]
    trial_num = len(existing_files) + 1
    while True:
        candidate = os.path.join(target_dir, f"Trial {trial_num:02d} - Part {part_label}.mp4")
        if not os.path.exists(candidate):
            return candidate
        trial_num += 1


def bring_live_view_to_front():
    found_hwnds = []

    def enum_cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.lower()
                if "live view" in title and "d3500 rec" not in title:
                    found_hwnds.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(enum_cb), 0)

    for hwnd in found_hwnds:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)


def is_dcc_running():
    res = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq CameraControl.exe"],
        capture_output=True,
        text=True,
        creationflags=0x08000000,
    )
    return "CameraControl.exe" in res.stdout


def send_dcc_action(action_name):
    if not os.path.exists(DCC_REMOTE_CMD):
        return False, "CameraControlRemoteCmd.exe not found"
    try:
        res = subprocess.run(
            [DCC_REMOTE_CMD, "/c", "do", action_name],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=0x08000000,
        )
        lines = [
            line.strip()
            for line in (res.stdout or "").splitlines()
            if line.strip() and "digiCamControl remote command line utility" not in line
        ]
        err = (res.stderr or "").strip()
        msg = " | ".join(lines) or err
        return res.returncode == 0, msg
    except Exception as e:
        return False, str(e)


class DSLRRecorderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("D3500 Rec")
        self.root.configure(bg="#1e1e1e")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)

        self.is_recording = False
        self.record_start_time = 0.0
        self.record_start_wall = 0.0
        self.current_target_dir = None
        self.current_audio_path = None
        self.blink_state = False
        self.blink_job = None
        self.stop_audio_event = threading.Event()
        self.audio_thread = None
        self.mic_failed = False
        self.mic_devices = {}

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox",
            fieldbackground="#2b2b2b",
            background="#3a3a3a",
            foreground="white",
            arrowcolor="white",
            bordercolor="#2b2b2b",
            lightcolor="#2b2b2b",
            darkcolor="#2b2b2b",
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("disabled", "#1a1a1a"), ("readonly", "#2b2b2b")],
            foreground=[("disabled", "#666666"), ("readonly", "white")],
        )

        controls = tk.Frame(root, bg="#1e1e1e", padx=16, pady=12)
        controls.pack(fill="both", expand=True)

        # --- 1. Blinking REC + elapsed timer bar ---
        self.rec_indicator = tk.Label(
            controls,
            text="",
            bg="#1e1e1e",
            fg="#1e1e1e",
            font=("Segoe UI", 10, "bold"),
            pady=2,
        )
        self.rec_indicator.pack(fill="x", pady=(0, 6))

        # --- 2. Add External Mic Checkbox (Top, Unchecked by default) ---
        self.add_mic_var = tk.BooleanVar(value=False)
        self.mic_check = tk.Checkbutton(
            controls,
            text="Add External Mic",
            variable=self.add_mic_var,
            command=self._on_mic_toggle,
            bg="#1e1e1e",
            fg="white",
            selectcolor="#333333",
            activebackground="#1e1e1e",
            activeforeground="white",
            font=("Segoe UI", 10),
            anchor="w",
        )
        self.mic_check.pack(fill="x", pady=(0, 4))

        # --- 3. Microphone Dropdown + Refresh Button ---
        mic_row = tk.Frame(controls, bg="#1e1e1e")
        mic_row.pack(fill="x", pady=(0, 8))

        self.selected_mic_var = tk.StringVar(value="None")
        self.mic_dropdown = ttk.Combobox(
            mic_row,
            textvariable=self.selected_mic_var,
            state="disabled",
            style="Dark.TCombobox",
            font=("Segoe UI", 9),
        )
        self.mic_dropdown.pack(side="left", fill="x", expand=True, ipady=2)

        self.refresh_mic_btn = tk.Button(
            mic_row,
            text="↻",
            command=self.refresh_mic_list,
            bg="#2b2b2b",
            fg="#cccccc",
            activebackground="#3a3a3a",
            activeforeground="white",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            width=3,
            state="disabled",
            cursor="hand2",
            )
        self.refresh_mic_btn.pack(side="left", padx=(4, 0))
        self.refresh_mic_list()
        
        # --- 4. Project Name Entry ---
        proj_row = tk.Frame(controls, bg="#1e1e1e")
        proj_row.pack(fill="x", pady=(0, 6))
        tk.Label(
        proj_row,
        text="Project:",
        bg="#1e1e1e",
        fg="#cccccc",
        font=("Segoe UI", 9),
        width=7,
        anchor="w",
        ).pack(side="left")
        self.project_var = tk.StringVar(value="MyProject")
        self.project_entry = tk.Entry(
        proj_row,
        textvariable=self.project_var,
        bg="#2b2b2b",
        fg="white",
        insertbackground="white",
        relief="flat",
        font=("Segoe UI", 10),
        )
        self.project_entry.pack(side="left", fill="x", expand=True, ipady=3)
        
        # --- 5. Part Entry (Integers Only -> formatted as 01) ---
        part_row = tk.Frame(controls, bg="#1e1e1e")
        part_row.pack(fill="x", pady=(0, 10))
        tk.Label(
        part_row,
        text="Part:",
        bg="#1e1e1e",
        fg="#cccccc",
        font=("Segoe UI", 9),
        width=7,
        anchor="w",
        ).pack(side="left")
        vcmd = (self.root.register(self._validate_int), "%P")
        self.part_var = tk.StringVar(value="1")
        self.part_entry = tk.Entry(
        part_row,
        textvariable=self.part_var,
        validate="key",
        validatecommand=vcmd,
        bg="#2b2b2b",
        fg="white",
        insertbackground="white",
        relief="flat",
        font=("Segoe UI", 10),
        )
        self.part_entry.pack(side="left", fill="x", expand=True, ipady=3)
        # --- 6. Start / Stop Button ---
        self.rec_btn = tk.Button(
        controls,
        text="● Start Recording",
        command=self.toggle_recording,
        bg="#d9383a",
        fg="white",
        font=("Segoe UI", 12, "bold"),
        width=20,
        height=2,
        relief="flat",
        cursor="hand2",
        )
        self.rec_btn.pack()
        # --- 7. Status / error label ---
        self.error_lbl = tk.Label(
        controls,
        text="",
        bg="#1e1e1e",
        fg=COLOR_ERROR,
        font=("Segoe UI", 8, "bold"),
        wraplength=250,
        justify="center",
        )
        self.error_lbl.pack(pady=(6, 0))
        self.anchor_bottom_right()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        threading.Thread(target=self.init_camera_background, daemon=True).start()

    def refresh_mic_list(self):
        current_selection = self.selected_mic_var.get()
        self.mic_devices = get_clean_input_devices()
        options = ["None"] + list(self.mic_devices.keys())
        self.mic_dropdown["values"] = options
        if current_selection in options:
            self.selected_mic_var.set(current_selection)
        else:
            self.selected_mic_var.set("None")

    def _on_mic_toggle(self):
        self.clear_error()
        if self.add_mic_var.get():
            self.refresh_mic_list()
            self.mic_dropdown.configure(state="readonly")
            self.refresh_mic_btn.configure(state="normal")
        else:
            self.mic_dropdown.configure(state="disabled")
            self.refresh_mic_btn.configure(state="disabled")

    @staticmethod
    def _validate_int(proposed_value):
        return proposed_value == "" or proposed_value.isdigit()

    def _get_target_folder(self):
        raw_proj = self.project_var.get().strip() or "Untitled"
        safe_proj = re.sub(r'[<>:"/\\|?*]', "_", raw_proj)

        raw_part = self.part_var.get().strip()
        part_num = int(raw_part) if raw_part.isdigit() else 1
        part_folder = f"{part_num:02d}"

        if getattr(sys, "frozen", False):  # running as an exe
            base_dir = os.path.dirname(sys.executable)
            # If the exe is in Releases, save in the project folder above it
            if os.path.basename(base_dir).lower() == "releases":
                base_dir = os.path.dirname(base_dir)
        else:
            base_dir = os.path.dirname(os.path.abspath(__file__))

        target_dir = os.path.join(base_dir, "recordings", safe_proj, part_folder)
        os.makedirs(target_dir, exist_ok=True)
        return target_dir

    def anchor_bottom_right(self):
        win_w, win_h = 285, 295
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        x = screen_w - win_w - 12
        y = screen_h - win_h - 48
        self.root.geometry(f"{win_w}x{win_h}+{x}+{y}")

    def raise_live_view_below_tk(self):
        bring_live_view_to_front()
        self.root.after(50, self._reassert_tk_topmost)

    def _reassert_tk_topmost(self):
        self.root.attributes("-topmost", True)
        self.root.lift()
        try:
            hwnd = self.root.winfo_id()
            user32.SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
            )
        except Exception:
            pass

    def init_camera_background(self):
        if not is_dcc_running():
            if os.path.exists(DCC_EXE):
                subprocess.Popen([DCC_EXE])
                time.sleep(5)
            else:
                self.show_error("Error: CameraControl.exe not found")
                return

        ok, msg = send_dcc_action("LiveViewWnd_Show")
        time.sleep(0.5)
        self.raise_live_view_below_tk()

        if not ok:
            self.show_error(f"Init Error: {msg}")

    def show_status(self, text, color):
        self.root.after(0, lambda: self.error_lbl.configure(text=text, fg=color))

    def show_error(self, text):
        self.show_status(text, COLOR_ERROR)

    def clear_error(self):
        self.root.after(0, lambda: self.error_lbl.configure(text=""))

    def _format_elapsed(self):
        elapsed = int(time.monotonic() - self.record_start_time)
        hrs, rem = divmod(elapsed, 3600)
        mins, secs = divmod(rem, 60)
        if hrs > 0:
            return f"{hrs:02d}:{mins:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    def _blink_loop(self):
        if not self.is_recording:
            return
        self.blink_state = not self.blink_state
        label_text = f"● RECORDING  {self._format_elapsed()}"

        if self.blink_state:
            self.rec_indicator.configure(text=label_text, bg="#ff1e1e", fg="#000000")
        else:
            self.rec_indicator.configure(text=label_text, bg="#000000", fg="#ff1e1e")

        self.blink_job = self.root.after(500, self._blink_loop)

    def start_blinking(self):
        self.record_start_time = time.monotonic()
        self.blink_state = False
        self._blink_loop()

    def stop_blinking(self):
        if self.blink_job is not None:
            self.root.after_cancel(self.blink_job)
            self.blink_job = None
        self.rec_indicator.configure(text="", bg="#1e1e1e", fg="#1e1e1e")

    def record_audio_worker(self, filename, device_index):
        try:
            with sf.SoundFile(filename, mode="w", samplerate=SAMPLE_RATE, channels=1) as file:
                def callback(indata, frames, time_info, status):
                    file.write(indata.copy())

                with sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    device=device_index,
                    callback=callback,
                ):
                    self.stop_audio_event.wait()
        except Exception as e:
            self.mic_failed = True
            self.show_error(f"Mic Error: {e}")

    def _finalize_take(self, target_dir, started_after, lav_wav_path):
        """Waits for .mov transfer and saves the MP4. Returns True only if the file was saved."""
        if not os.path.isdir(DCC_SESSION_DIR):
            self.show_error(f"Save failed: folder not found: {DCC_SESSION_DIR}")
            return False

        for _ in range(45):
            time.sleep(1)
            mov_files = glob.glob(os.path.join(DCC_SESSION_DIR, "*.MOV")) + glob.glob(
                os.path.join(DCC_SESSION_DIR, "*.mov")
            )
            recent_movs = [f for f in mov_files if os.path.getmtime(f) >= started_after - 2]
            if recent_movs:
                newest_mov = max(recent_movs, key=os.path.getmtime)
                # Stage as _tmp_ so it isn't counted as a finished file while locking/stitching
                temp_mov_path = os.path.join(target_dir, f"_tmp_{os.path.basename(newest_mov)}")

                moved = False
                for _ in range(25):
                    try:
                        shutil.move(newest_mov, temp_mov_path)
                        moved = True
                        break
                    except PermissionError:
                        time.sleep(0.5)
                    except Exception as e:
                        self.show_error(f"MOV Move Error: {e}")
                        return False

                if not moved:
                    self.show_error("MOV locked by digiCamControl—check Session1")
                    return False

                final_mp4_path = get_next_trial_path(target_dir)

                if lav_wav_path and os.path.exists(lav_wav_path):
                    try:
                        stitch_av_and_cleanup(temp_mov_path, lav_wav_path, final_mp4_path)
                    except Exception as e:
                        self.show_error(f"Stitch Error: {e}")
                        return False
                else:
                    # Camera-only take: rename/remux cleanly to 'XX TRIAL.mp4' without re-encoding
                    try:
                        subprocess.run(
                            [
                                "ffmpeg", "-y",
                                "-i", temp_mov_path,
                                "-c", "copy",
                                final_mp4_path,
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            text=True,
                            creationflags=0x08000000,
                            check=True,
                        )
                        if os.path.exists(final_mp4_path) and os.path.getsize(final_mp4_path) > 0:
                            os.remove(temp_mov_path)
                    except Exception as e:
                        self.show_error(f"Camera Save Error: {e}")
                        return False

                if os.path.exists(final_mp4_path) and os.path.getsize(final_mp4_path) > 0:
                    return True
                self.show_error("Save failed: the MP4 is missing or empty")
                return False

        self.show_error("Save failed: no video arrived in Session1")
        return False


    def toggle_recording(self):
        if not self.is_recording:
            self.start_recording()
        else:
            self.stop_recording()

    def _trigger_camera_start(self):
        send_dcc_action("LiveViewWnd_Show")
        self.raise_live_view_below_tk()

        ok, reply = send_dcc_action("StartRecord")
        if not ok:
            self.show_error(f"Camera Error: {reply or 'Failed to start'}")
        elif reply and "error" in reply.lower():
            self.show_error(f"Camera Error: {reply}")

    def _trigger_camera_stop(self, target_dir, started_after, lav_wav_path):
        try:
            ok, reply = send_dcc_action("StopRecord")
            if not ok:
                self.show_error(f"Stop Error: {reply or 'Failed to stop'}")
            elif reply and "error" in reply.lower():
                self.show_error(f"Stop Error: {reply}")

            # If the mic failed, keep the camera's own audio instead of an empty lav file
            mic_failed = self.mic_failed
            if mic_failed:
                lav_wav_path = None

            if self._finalize_take(target_dir, started_after, lav_wav_path):
                if mic_failed:
                    self.show_error("Saved with camera audio only (mic failed)")
                else:
                    self.show_status("Recording saved successfully!", COLOR_SUCCESS)
        except Exception as e:
            self.show_error(f"Save Error: {e}")
        finally:
            # Allow the next take only once this one is finished
            self.root.after(0, lambda: self.rec_btn.configure(state="normal"))

    def start_recording(self):
        use_ext_mic = self.add_mic_var.get()
        selected_mic = self.selected_mic_var.get()

        if use_ext_mic and (selected_mic == "None" or selected_mic not in self.mic_devices):
            self.show_error("Select a microphone from the dropdown first!")
            return

        self.clear_error()
        self.mic_failed = False
        self.current_target_dir = self._get_target_folder()
        self.record_start_wall = time.time()

        self.is_recording = True
        self.rec_btn.configure(text="■ Stop Recording", bg="#333333")
        self.mic_check.configure(state="disabled")
        self.mic_dropdown.configure(state="disabled")
        self.refresh_mic_btn.configure(state="disabled")
        self.project_entry.configure(state="disabled")
        self.part_entry.configure(state="disabled")
        self.start_blinking()

        if use_ext_mic:
            device_idx = self.mic_devices[selected_mic]
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.current_audio_path = os.path.join(
                self.current_target_dir, f"_tmp_lav_{timestamp}.wav"
            )

            self.stop_audio_event.clear()
            self.audio_thread = threading.Thread(
                target=self.record_audio_worker,
                args=(self.current_audio_path, device_idx),
                daemon=True,
            )
            self.audio_thread.start()
        else:
            self.current_audio_path = None

        threading.Thread(target=self._trigger_camera_start, daemon=True).start()

    def stop_recording(self):
        self.is_recording = False
        self.stop_blinking()
        self.rec_btn.configure(text="● Start Recording", bg="#d9383a", state="disabled")
        # Show the yellow message the moment Stop is clicked
        self.error_lbl.configure(text="Compiling recording...", fg=COLOR_WORKING)
        self.root.update_idletasks()
        self.mic_check.configure(state="normal")
        if self.add_mic_var.get():
            self.mic_dropdown.configure(state="readonly")
            self.refresh_mic_btn.configure(state="normal")
        self.project_entry.configure(state="normal")
        self.part_entry.configure(state="normal")

        if self.audio_thread and self.audio_thread.is_alive():
            self.stop_audio_event.set()
            self.audio_thread.join(timeout=2)

        target_dir = self.current_target_dir
        started_after = self.record_start_wall
        lav_wav_path = self.current_audio_path
        threading.Thread(
            target=self._trigger_camera_stop,
            args=(target_dir, started_after, lav_wav_path),
            daemon=True,
        ).start()

    def on_close(self):
        if self.is_recording:
            self.stop_recording()
        self.root.destroy()
        os._exit(0)

if __name__ == "__main__":
    root = tk.Tk()
    app = DSLRRecorderApp(root)
    root.mainloop()