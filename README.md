# D3500 Rec

A small Windows app that records video on a Nikon D3500 and, optionally, audio from a wireless lavalier mic. It then combines them into one MP4.

It shows a compact, always-on-top window in the bottom-right corner of your screen with a Start/Stop button and a recording timer.

## Platforms and tools

| Part | Used for |
|---|---|
| Windows | Required. The app uses Windows system calls and `.exe` tools. |
| Python 3 and Tkinter | The app and its window |
| digiCamControl | Controls the camera over USB |
| FFmpeg | Audio analysis and creating the MP4 |

## Hardware

- Nikon D3500
- USB data cable from the camera to the PC
- Optional: a wireless lav mic whose receiver shows up as a recording device in Windows

## Installation

1. **Python 3.** Install from [python.org](https://www.python.org/). Tick "Add Python to PATH" and keep Tkinter selected.
2. **Python packages:**

   ```
   pip install numpy scipy sounddevice soundfile
   ```

3. **FFmpeg.** Install it and add it to your PATH. Check with `ffmpeg -version` in a new terminal.
4. **digiCamControl.** Install it from [digicamcontrol.com](https://digicamcontrol.com/) in the default location:

   ```
   C:\Program Files (x86)\digiCamControl\
   ```

5. **digiCamControl session folder.** Videos must be transferred to the PC, into:

   ```
   Pictures\digiCamControl\Session1
   ```

   If your paths differ, edit `DCC_EXE`, `DCC_REMOTE_CMD` and `DCC_SESSION_DIR` at the top of the script.

## Usage

1. Turn on the camera and connect it by USB.
2. Run the script (replace the name with your file's name):

   ```
   python d3500_rec.py
   ```

3. digiCamControl starts if needed, and live view opens.
4. To use the lav mic, tick **Add External Mic** and choose it from the list. Press **↻** to refresh the list.
5. Enter a **Project** name and a **Part** number.
6. Click **● Start Recording**, then **■ Stop Recording** when you're done.
7. Wait for the file to finish saving before closing the app.

**Stop the recording before closing the window.** Closing mid-take exits immediately, so the take isn't processed and the camera may keep recording.

## Output

Files are saved next to the script:

```
recordings/
└── MyProject/
    └── 01/
        ├── Trial 01 - Part 01.mp4
        └── Trial 02 - Part 01.mp4
```

## How it works

1. **Launch:** the app opens digiCamControl and its live view.
2. **Start:** it starts recording the mic (if selected), then tells the camera to record.
3. **Stop:** it stops the mic and the camera, then waits about 45 seconds for the `.MOV` to appear in `Session1`.
4. **Sync:** if a mic was used, it compares the speech rhythm in the camera audio and the lav audio to find the delay between them, from 0 to 0.8 seconds. If the analysis fails, it uses 0.2 seconds.
5. **Save:** the video is copied without re-encoding. With a mic, the camera audio is replaced by the lav audio (AAC, 192 kbps).
6. **Cleanup:** temporary files are removed after the MP4 is created. **With a mic, this includes the original `.MOV` and `.wav`.**

## Troubleshooting

| Problem | What to check |
|---|---|
| `CameraControl.exe not found` | digiCamControl's install path |
| Live view doesn't open | Camera is on, USB is connected, and no other camera software is using it |
| Mic not listed | It appears in Windows sound settings; then press **↻** |
| No MP4 appears | Look for the `.MOV` in `Session1` and `_tmp_` files in the project folder |
| `Stitch Error` or `Camera Save Error` | FFmpeg is installed and on your PATH |
| Audio out of sync | The camera's own mic needs to hear your speech clearly for matching to work |
