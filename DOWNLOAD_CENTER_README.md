# Download Center — User Guide (English & ភាសាខ្មែរ)

## English Guide (Simple Steps)

### 1. What Download Center Does
Download Center helps you **search, inspect rights, download safely, and send permitted videos straight into Khmer translation & dubbing** inside Ai Summarai Studio:
- **Approved Sources (`config/sources.json`)**: Editable list including Blender Video (Open Movies), Internet Archive, Wikimedia Commons, YouTube Creative Commons search, 80+ supported social/open platforms (gated by Rights Check), and Official Streaming portals (`view_only` with no download button).
- **Zero Bypass Policy**: Never bypasses DRM, paywalls, logins, age locks, region locks, or browser cookies. Never includes pirate/re-upload sites.

### 2. How to Use
1. Click **📥 Download Center** in the top toolbar (or on the start dropzone).
2. **Paste Link & Check Rights**:
   - Paste one or multiple video URLs, or click **Add My Local Video**.
   - Click **Check Links (No Download)** — reads title, creator, duration, subtitles, and licence without downloading.
   - If the licence is `Unknown / All Rights Reserved`: download stays **blocked**. Click **Ask Permission** to copy a polite English + Khmer message to send to the owner yourself.
   - If it is your own video or you have written permission: **tick the box yourself** and type a note or attach proof.
3. **Search (Drama, Anime, 3D Movie, AI Drama)**:
   - Filter by keyword, category chip, source, and licence (`Public Domain / CC0`, `CC BY / SA`, `NC Allowed`).
   - Add your own YouTube Data API v3 key via **🔑 YouTube CC Key** (stored locally in SQLite settings, never logged) to search YouTube Creative Commons videos (`videoLicense=creativeCommon`).
   - Sites marked **Watch Only (`view_only`)** open in the **Browser** tab with no download button.
4. **Built-in Browser**:
   - Uses `PySide6.QtWebEngineWidgets` with domain guard: only approved sources open inside the tool; other sites open in your normal browser.
   - Click **Check This Video** anytime to inspect the current page's URL. If built-in playback lacks a proprietary codec (such as H.264), click **Open in External Browser**.
5. **Queue & Library -> Translation**:
   - Default 2 concurrent downloads with progress, speed, **Pause/Resume (`.part`)**, **Cancel**, and **Retry**.
   - Every downloaded file saves a companion `<video>.rights.json` record and never overwrites existing files.
   - When **Translate after download** is enabled (or clicking **Translate** in Library), original `.srt`/`.vtt` subtitles are loaded first; otherwise speech/OCR extraction runs and hands straight into Khmer translation and your Review Table.
   - Exporting SRT/ASS/MP4 writes a `<output>_credit.txt` attribution file automatically when required.

### 3. Startup Requirements & Windows Installer
- **Requirements**: Python 3.10+, `PySide6` (including `PySide6.QtWebEngineWidgets`), `yt-dlp`, `FFmpeg`/`FFprobe`, and a JS runtime (`Node.js` or `Deno`) for YouTube extractors.
- **Keep Extractors Updated**: Click **⬆️ Update yt-dlp** or **🧪 Test Site (`--simulate`)**.
- **Build Windows App / Installer**: Run `BUILD_INSTALLER.bat` (`tools/build_app.py` + `AiSummarai.spec`).

---

## សៀវភៅណែនាំប្រើប្រាស់ Download Center (ភាសាខ្មែរសាមញ្ញ)

### ១. មុខងារសំខាន់ៗ
**Download Center** អនុញ្ញាតឲ្យអ្នក **ស្វែងរក • ពិនិត្យសិទ្ធិ/អាជ្ញាប័ណ្ណ • ទាញយក • បញ្ជូនទៅបកប្រែភាសាខ្មែរ** នៅក្នុង Tool តែមួយ៖
- **បញ្ជីប្រភពអនុញ្ញាត (`config/sources.json`)**៖ អាចកែប្រែបានដោយផ្ទាល់ រួមមាន Blender Open Movies, Internet Archive, Wikimedia Commons, YouTube Creative Commons API, បណ្ដាញសង្គម 80+ (ឆ្លងកាត់ការពិនិត្យសិទ្ធិរាល់លើក) និងវេបសាយផ្លូវការប្រភេទ `view_only` (មើលក្នុង Browser ប៉ុណ្ណោះ គ្មានប៊ូតុងទាញយក)។
- **គោលការណ៍សុវត្ថិភាព និងច្បាប់**៖ មិនរំលង DRM, ការបង់ប្រាក់ (Paywall), ការ Login ឬ Cookies ឡើយ និងមិនបន្ថែមវេបសាយលួចចម្លង (Pirate sites) ទេ។

### ២. របៀបប្រើប្រាស់
1. ចុចប៊ូតុង **📥 Download Center** នៅលើ Toolbar ខាងលើ ឬលើផ្ទាំងចាប់ផ្តើម។
2. **បិទភ្ជាប់ Link & ពិនិត្យសិទ្ធិ**៖
   - បិទភ្ជាប់ Link វីដេអូ ឬជ្រើសរើសវីដេអូផ្ទាល់ខ្លួនរបស់អ្នក។
   - ចុច **🔍 ពិនិត្យសិទ្ធិ និងព័ត៌មាន** ដើម្បីមើលចំណងជើង ម្ចាស់ និងអាជ្ញាប័ណ្ណដោយមិនទាន់ទាញយក។
   - បើអាជ្ញាប័ណ្ណជា `Unknown`៖ ការទាញយកត្រូវបាន **បិទ** — អ្នកអាចចុច **✉️ ស្នើសុំការអនុញ្ញាត** ដើម្បីចម្លងសារសុំសិទ្ធិជាខ្មែរ និងអង់គ្លេសផ្ញើទៅម្ចាស់វីដេអូដោយខ្លួនឯង។
   - បើជាវីដេអូផ្ទាល់ខ្លួន ឬមានការអនុញ្ញាតជាលាយលក្ខណ៍អក្សរ៖ **ធីកប្រអប់បញ្ជាក់ដោយខ្លួនឯង** រួចសរសេរចំណាំ ឬភ្ជាប់ឯកសារភស្តុតាង។
3. **ស្វែងរកតាមប្រភេទ (Search)**៖
   - ស្វែងរកតាមពាក្យគន្លឹះ ប្រភេទ (**Drama, Anime, 3D Movie, AI Drama**) ប្រភព និងអាជ្ញាប័ណ្ណ។
   - សម្រាប់ YouTube Creative Commons សូមបញ្ចូល API Key ផ្ទាល់ខ្លួនតាមប៊ូតុង **🔑 YouTube CC Key** (រក្សាទុកក្នុងម៉ាស៊ីនផ្ទាល់ខ្លួនប៉ុណ្ណោះ)។
4. **Browser ក្នុង Tool**៖
   - បើកបានតែ Site ក្នុងបញ្ជីអនុញ្ញាត (`config/sources.json`)។ Link ផ្សេងទៀតនឹងសួរដើម្បីបើកក្នុង Browser ធម្មតារបស់កុំព្យូទ័រ។ ចុច **🔍 ពិនិត្យវីដេអូនេះ** ដើម្បីត្រួតពិនិត្យ Link ដែលកំពុងមើល។
5. **ទាញយក និងបញ្ជូនទៅបកប្រែ**៖
   - ទាញយកព្រមគ្នា 2 ឯកសារ មានល្បឿន %/MBps ព្រមទាំងអាច **Pause / Resume / Cancel / Retry**។
   - រក្សាទុក `<video>.rights.json` នៅជាប់ឯកសារជានិច្ច និងមិនសរសេរជាន់ឯកសារដើមឡើយ។
   - ពេលចូលការបកប្រែ Tool នឹងប្រើ Subtitle ដើម (បើមាន) មុនគេ បន្ទាប់មក Speech-to-Text ឬ OCR ហើយបង្ហាញក្នុងតារាង Review Table មុន Export (រួមជាមួយ `<output>_credit.txt` សម្រាប់គោរពកម្មសិទ្ធិ)។

### ៣. ការតំឡើង និង Export កម្មវិធី Windows (.exe)
- ចុច **⬆️ Update yt-dlp** ពេល Extractor ត្រូវការអាប់ដេត និង **🧪 Test Site (`--simulate`)** ដើម្បីតេស្ត Link។
- ដំណើរការ `BUILD_INSTALLER.bat` ដើម្បីផលិត `dist/AiSummarai/AiSummarai.exe` និង Windows Installer។
