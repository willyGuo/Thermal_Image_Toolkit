# Thermal Image Toolkit

PyQt5 熱影像分析工具，支援 RAW／一般影像、NUC、BPR、Temporal Drift，以及 Image／UVC 演算法比較。

## 啟動

`UVC > Dual UVC Compare` supports 2, 3, or 4 cameras. Set **Camera Count**
before starting; each active slot must select a different camera. Image Name
supports the shared presets and `Custom...`. Three/four cameras use a grid preview.
`Capture Pair` (2 cameras) / `Capture All` (3 or 4) saves each camera PNG and
`ImageNameA_vs_ImageNameB[_vs_ImageNameC_vs_ImageNameD].png`, plus JSON/TXT metadata.
The overview and recording use a two-column grid with separate name headers;
images retain their source sizes and differing dimensions are padded with black.
Long custom names are shortened only in the overview filename to fit Windows limits.
Recording includes all selected cameras at the lowest reported camera FPS (invalid
FPS uses the default). Names, camera choices and camera count lock during recording.
Setting provides independent horizontal mirror controls for Camera A through D.
Capture/recording use the latest available frames and are not hardware synchronized.

```powershell
python -m pip install PyQt5 numpy opencv-python openpyxl matplotlib scipy
python main.py
```

也可以使用 `python -m thermal_toolkit`。`main.py` 是啟動與相容入口，實作已移至 `thermal_toolkit/`；執行或交付原始碼時需保留整個套件資料夾。

## Serial Terminal（Virtual COM）

連線後可在指令欄輸入 `GET liveview tone_curve`，以表格查看 SoC 的 ISP API Tone Curve 設定讀回，包含開關、模式、AGC LUT 版本、Y/V 混合值及左 65／右 17 組手動節點。新版 SoC 自動展開輸入時，會顯示基準值與倍率，例如 `u12=clamp((RAW12-2380)*32,0,4095)`，RAWALL 格式倍率仍為固定 ×16。表格 X 使用展開後、乘以 16 前的 RAW12 座標，原始 RAW 約為 `offset+X/gain`，Y 為 0～4095。`manual LUT active=no` 表示列出的手動表當下未啟用。此指令需要支援 Tone Curve 讀回的新韌體。

在左上角的功能選單直接點選 **Serial Terminal**，連接 USB CDC COM。Toolkit 完成 `HELLO` 握手後，以 `LIST system settings` 和 `GET system status` 讀取裝置設定與狀態。一般 COM／echo 韌體可使用右側 Console。

右側的 **Console** 和 **UVC Preview** 共用指令輸入欄及 UVC 工具列。選擇相機後按 **Start Camera** 即可預覽，無須先開啟 COM。多台相機時，請確認選取的 UVC 相機與要調整的 COM 裝置相符。

- 切回 **Console** 可看完整收發紀錄。預覽時下方顯示最新一行，兩個分頁都可以送指令，切換不中斷錄影。
- 連上支援 `GET raw points` 的韌體後，在左側 **Sensor & Lens** 底部可找到 **DN Points**。板端 Liveview 要啟動，電腦不開預覽也能讀取。按 **Read** 讀一次，或在指令欄輸入 `GET raw points` 查看回覆。按 **Live** 以 1、5 或 10 Hz 更新，預設 5 Hz。收合 Sensor & Lens 時仍會持續更新，更新頻率不會改動 Liveview 的 FPS 設定。校正或檔案傳輸期間暫停更新，離開 Serial Terminal 或中斷連線後停止。
- 按 **Pause** 暫停三點讀取，保留最後一筆 DN、座標及預覽標記，UVC 畫面仍會繼續播放。按 **Read** 更新一次，或按 **Live** 恢復連續讀取。**Show DN** 與 **Clear** 之間只在讀取異常時顯示紅色提示。按 **Clear** 會停止三點更新並清除讀值和標記，不會清除 Console 或中斷錄影。
- **Min、Max、Center** 取自同一張 RAW，在 FFC、BPR 階段之後，降噪與 AGC 之前。畫面顯示 `value / counts_per_dn` 換算的 DN，保留三位小數，尚未換算物溫。座標從原始影像左上角 `(0, 0)` 起算，中心固定在 `(320, 240)`。極值相同時取逐列從左到右、由上到下遇到的第一點。
- 選擇與 COM 對應的 **640×480** UVC 相機預覽一般影像時，藍、紅、綠十字分別代表 Min、Max、Center。左側 **Show DN** 預設勾選，十字旁會顯示同色的 DN 數值。取消勾選可隱藏數字，保留十字。此選項同時套用於主畫面和獨立預覽視窗。十字跟隨裝置與電腦端的鏡像設定，欄位仍顯示原始座標。兩路各自更新，移動物體的位置可能有時間差。十字和數字只用於預覽，不會寫入擷取圖片或錄影。使用 Test Pattern 時隱藏標記。
- 在 **Setting → Appearance → Log / Console Font Size** 選擇 10～28 px，按 **Apply** 可同步調整 Log、Console 與預覽下方最新一行的字體。Console 以亮綠色標示 `OK`、`PASS` 和 `"ok": true`，以紅色標示 `FAIL`、`"ok": false`、逾時與 `ERROR` 訊息。若看到 `ERROR  SET liveview mipi_source 5: SETTING_REJECTED`，紅字會包含裝置拒絕的指令與原因。
- **Live Gray Statistics (8-bit)** 每 0.5 秒分析整張 UVC 灰階影像，排除 FPS 疊字。預設顯示 Min、Max、Mean、Std Dev、P1、P99。按 **All 17** 展開其他數值。完整直方圖在 **Single UVC Statistic**。
- 上方狀態列的 **RX** 是電腦收到並解碼的幀率，**Preview** 是預覽介面取用的幀率。若 RX 約 60 而 Preview 約 35，代表部分影格未進入預覽。若兩者都約 35，需再比對板端處理時間、UVC 傳輸及電腦解碼效能。
- **Keep Preview on Top** 旁的 **Show FPS** 與 **Single UVC Statistic** 同步，預設開啟。取消勾選會移除預覽、子視窗、擷取圖片及錄影畫面左上角的 FPS 疊字。灰階統計仍使用沒有疊字的影像。
- 雙擊影像可在獨立視窗放大影像。主視窗會回到 **Console**，灰階統計與錄影計時只在主視窗顯示。勾選 **Keep Preview on Top** 可置頂。雙擊子視窗影像或關閉視窗可收回預覽。最小化時畫面暫回主視窗。切換到其他功能時，子視窗仍持續更新。
- **UVC Capture** 儲存 PNG、直方圖及分析報告。**Record UVC** 開始錄製 AVI，按 **Stop UVC** 結束。左側 **RAW Capture to PC** 仍透過 Virtual COM 接收 RAW，兩組操作分開控制。
- 按 **Open Last Result Folder** 開啟最近一次輸出的資料夾。預覽時可用底部 **Information / Log** 展開工具執行紀錄。

在 Console 輸入框按 **↑** 回看本次開啟 Toolkit 後送出的指令，按 **↓** 往較新的指令移動，回到最後會還原原本的草稿。可修改後按 **Enter** 重送。

**Device Settings → Gamma** 可在 Liveview 運行中預覽 Gamma。調整 **Enable** 或滑桿，亦可輸入 0.10～3.00，間距 0.05。**Active** 是目前的預覽，**Saved** 是保存在相機的設定。

- **Write** 一次保存開關和數值到相機的 `isp_atto640_0.cfg`，保留一份 `.bak` 備份。無須來回傳送檔案或重啟 Liveview。
- **Read** 取消未儲存的預覽，立即將上次保存的曲線與開關套用至相機。相機確認後，**Active** 與 **Saved** 會一致。此操作不會寫入 CFG。要只查詢狀態，可在 Console 輸入 `GET gamma value`。
- 顯示 **Custom** 代表曲線無法精確對應到滑桿數值。可單獨切換開關並保存。選擇新數值再按 Write 會覆蓋原曲線。
- 透過 File Transfer 上傳完整 ISP CFG 後，先重啟 Liveview，再調整 Gamma。

**Device Settings → Liveview → Video Output** 可在 Liveview 運行時切換輸出。韌體回報 `output_route` 時才會顯示此選項。

**Device Settings → Liveview → CPLD Reset** 控制 NT533 的 `L_GPIO(3)`。當裝置提供 `cpld_reset` 時才會出現。選擇後按 **Write**，按 **Read** 可更新裝置最後回報的電位及計時狀態。UART **1. Liveview → 8. CPLD Reset control** 與 Virtual COM 共用此設定。

| Choice | Serial Terminal 指令 | 行為 |
|---|---|---|
| Auto | `SET cpld reset AUTO` | APP 啟動時的預設值。DSI 首幀提交成功後 100 ms 拉 High，DSI 關閉時拉 Low |
| Force LOW | `SET cpld reset LOW` | 立即將 CPLD 保持在重置狀態 |
| Force HIGH | `SET cpld reset HIGH` | 立即解除 CPLD 重置 |

手動控制可在 DSI 停止時使用。切換影像來源、重啟 Liveview、斷線後重新連接都會保留手動電位。切回 Auto 時沿用本輪首幀的時間，已滿 100 ms 會直接輸出 High。此設定不寫入 CFG。若曾從 UART 操作，按 **Read** 或送 `GET cpld reset` 查看最新狀態。電位顯示來自韌體紀錄，實際電壓需另行量測。

| Choice | 輸出 |
|---|---|
| UVC Only | 電腦開啟 UVC 預覽後送出 MJPEG，預設模式 |
| MIPI DSI Only | 只更新面板。Serial Terminal 會顯示 **UVC Paused**，Virtual COM 仍可操作 |
| UVC + MIPI DSI | 面板持續更新。電腦同時可開啟或關閉 UVC 預覽 |

Serial Terminal 以裝置回報的 `output_route_active` 判定當前輸出。切到 **MIPI DSI Only** 時，會結束進行中的 UVC 錄影、清除預覽並把統計顯示為 `--`。切回有 UVC 的輸出後，若能辨識原相機，會等收到新影格再恢復預覽。若無法辨認相機或已按 **Stop Camera**，請重新選擇相機並按 **Start Camera**。錄影需另外按 **Record UVC** 重新開始。

先選 **UVC + MIPI DSI** 並按 **Write**，確認面板正常後再視需要切至 **MIPI DSI Only**。按 **Read** 可核對已保存的選項和下方的 **Active output**。Console 可用 `GET liveview output_route` 查保存值、`GET liveview status` 查運行路徑與 DSI 送幀計數。

新版 NT533 韌體切換 **Image Source** 時保持 LCD0 開啟。USB 傳輸逾時只暫停 UVC 送幀，板子持續供電時 MIPI 會繼續運作。接回 USB 後重新開啟 UVC 預覽，等裝置完成上一筆傳輸的清理即可收到新影格。

**Video Output** 的 `dropped` 包含佇列已滿的次數 `dsi_overruns`。例如 `dropped 4 (3 due to a full queue)` 代表四張失敗中有三張是佇列已滿。偶發 `-55` 只略過當幀。佇列連續滿 2 秒時，新版韌體會在背景重啟 MIPI，**DSI restarts** 顯示成功重啟次數。再按 **Read** 確認 `submitted` 持續增加，並核對接收端畫面。若復原失敗或因其他 DSI 錯誤退回 **UVC Only**，請檢查面板驅動與連接後再按 **Write**。

**Device Settings → Liveview → Image Source** 集中選擇影像來源。下拉選單的分隔線將選項分成三組。選好後按 **Write**，按 **Read** 核對目前的輸出。UVC Only 只列一般影像與測試圖。使用 MIPI 請先更新 NT533 APP 和支援完整數值範圍的 `disp_ifdsi_lcd1_nt35510.ko`。一般影像與測試圖還需載入 `nvt_fb.ko`。將 **Video Output** 設為 **UVC + MIPI DSI** 或 **MIPI DSI Only** 即可啟用 MIPI。

| Image Source | UVC 有啟用時 | MIPI 有啟用時 |
|---|---|---|
| Normal Video | 640×480 熱影像 | 1280×480 RGB888 熱影像 |
| Sensor、TDC、NUC、FFC、BPR RAW | 640×480 熱影像 | 1280×480 灰階 RGB888，從第 1 列起每個 RAW16 像素先送低位元組，再送高位元組 |
| Test Pattern 1～10 | 640×480 測試圖 | 1280×480 RGB888 測試圖 |

**Normal Video 和 Test Pattern** 每列依序送出 `0 P1 0 P2 … 0 P640`。從 1 開始編號，位置 1、3、5… 的 RGB 都是 `00 00 00`。接收端取每對的第二個像素，也就是位置 2、4、6…，即可還原 640×480 的原圖。

**RAW** 每列依序送出 `P1_L P1_H P2_L P2_H … P640_L P640_H`，每對的兩個位置都要保留。例如前兩個像素為 `0x1234` 和 `0xABCD`，有效位元組依序為 `34 12 CD AB`。NT533 啟用 YCbCr → RGB，RAW 的 Cb、Cr 固定為 `0x80`，因此預期接收到 `34 34 34 | 12 12 12 | CD CD CD | AB AB AB`。所有來源都從第 1 列開始傳送，沒有自訂 Header。

例如從 **NUC RAW** 直接選 **Test Pattern 7**，雙輸出會一起顯示第 7 張測試圖。此時裝置將 MIPI 來源存為 Normal Video，重啟 Liveview 後回到熱影像。選回任一 RAW 會立即清除測試圖，之後切到 **Normal Video** 不會再次出現舊圖。

UVC 和 MIPI 共用 **Liveview → FPS**（30 或 60 FPS）。變更 FPS 請重啟 Liveview。

按 **Write** 後，選單會依照裝置回覆顯示實際來源，**Active output** 顯示目前的輸出路徑。雙輸出選 BPR RAW 成功時會看到 `MIPI: BPR RAW`，對應 `GET liveview status` 的 `output_route_active=2`、`mipi_source_active=5`。來源為 0 時，`test_pattern` 會顯示一般影像（0）或測試圖編號（1～10）。

若切換遭拒，請依提示檢查。`MIPI_FULL_RANGE_REQUIRED` 表示裝置無法確認完整數值範圍，請確認已載入新版面板模組，且 LCD0 開啟時 `/sys/module/disp_ifdsi_lcd1_nt35510/parameters/full_range` 為 `Y`。`MIPI_OSD_INIT_FAILED` 表示遮罩初始化失敗，請檢查 `nvt_fb.ko` 和 FB0 是否可用。

解碼 RAW 時，接收端直接保存 DSI 的 RGB888 有效像素，去掉傳輸協定封包和列尾填充，從第一列開始連續保存。接收端請停用額外的色彩轉換、縮放和濾波。請分開擷取不同來源。從 Toolkit 根目錄執行下列指令即可離線解碼。

```text
python -m thermal_toolkit.mipi_raw capture.bin decoded --format rgb888
```

每幀 RGB888 有 1,843,200 個位元組。新版面板模組的預期輸出為 `R=G=B`。工具會取每組的第一個位元組，依收到的順序直接寫入 little-endian RAW16 檔。請用已知輸入驗證 0～255 沒有縮放或截斷。若有兩個分量整幀均為 `0x80`，工具會取出剩下的分量。若指定 `--channel 0`、`1` 或 `2`，會直接取每組的第一、二或三個位元組，略過分量一致性檢查。已取出 Y 的檔案用 `--format y`，NV12 緩衝區用 `--format nv12`。

**版本相容性**　新版解碼器預期每個像素的低位元組在前。影格沒有位元組順序標記，`--channel` 只控制 RGB 分量。舊 APP 擷取的高位元組在前資料請使用原版解碼器，否則 `0x1234` 會被讀成 `0x3412`。

每個完整影格依接收順序存成 640×480 little-endian RAW16，每檔 614,400 B，保留原始數值。資料沒有來源、倍率、時間戳或流水號，因此解碼器不產生額外的 JSON，也不略過相同影格。請記錄拍攝時的來源和校正狀態，僅在原始數值採用 Q3 時除以 8 換算 DN。

解碼器會先確認同一幀的 `.raw` 和 `.json` 檔名都能使用。若其中一個已存在，解碼會停止並保留原檔，請改用新目錄重試。若寫入途中發生錯誤，解碼器會清除該幀這次新建的檔案，先前已完成的影格會保留。

在 **Serial Terminal → Device Settings → Group** 的 **Noise** 分類下，選 **Temporal_NR**（時間降噪）或 **Spatial NR**（空間降噪）。選單只列出已連線韌體支援的功能。

| Setting | Choice | 用途 |
|---|---|---|
| Enable | Off / On | 關閉或恢復該濾波器在本次連線中上次選的強度。尚無紀錄時 Temporal_NR 使用 High，Spatial NR 使用 Low |
| Strength | Low / Medium / High | Spatial NR 的 Low 保留較多細節，High 平滑較強。Temporal_NR 的 Low 跟隨移動較快，High 適合固定場景 |

兩者分別透過 **Enable** 開關。關閉時 **Strength** 會顯示上次的強度並鎖定。選 **Enable → On** 後即可調整 **Strength**，選好後按 **Write** 保存到 `tiffany_thermal.cfg`，下一個處理幀生效。按 **Read** 可確認保存值。新建 CFG 的 Spatial NR 預設 Low，舊 CFG 未指定時維持 Off。

`temporal_nr_strength` 和 `spatial_nr_strength` 各自用 0、1、2、3 表示四個檔位。Console 可用 `GET liveview spatial_nr_strength` 查詢，或用 `SET liveview spatial_nr_strength 2` 設成 Medium。兩者都作用於 UVC 與 MIPI DSI 預覽，AGC 統計、匯出 RAW 和 ISP 降噪設定保持不變。若連線的舊韌體只支援 `mesh_filter_strength`，Toolkit 會自動使用該欄位，介面仍顯示 **Spatial NR**。

**Device Settings → Liveview → FPS** 可選擇 30 或 60 FPS。使用 APP 抽幀的 NT533 韌體時，ATTO640 固定以 60 FPS 模式取像。選擇 30 FPS 時，APP 依時間戳抽幀，60 FPS 時逐張處理。寫入後用 **Maintenance → Restart Liveview** 套用輸出幀率。重新連線後再開啟預覽。

**Sensor & Lens** 可分別讀取 Sensor ADC、VTEMP_D 與 Lens Temp。連線後，Toolkit 依 `LIST sensor commands` 顯示 ATTO640 支援的 GSK、GFID、TINT、CINT。按 **Read** 讀取目前值，在固定的 `0x` 後輸入十六進位數字，再按 **Write**。韌體寫入、回讀驗證並確認儲存至 `tiffany_thermal.cfg` 後，Toolkit 才顯示已存檔。下次開機或重啟 Liveview 時會套用。Application CFG 中的 `off` 表示略過該欄位。

| 欄位 | 輸入範圍 | Console 寫入範例 | CFG key |
|---|---|---|---|
| GSK | `0000–03FF` | `SET sensor gsk 0x016D` | `sensor_gsk` |
| GFID | `0018–00DD` | `SET sensor gfid 0x00AE` | `sensor_gfid` |
| TINT | `000A–05D6`（APP 抽幀韌體） | `SET sensor tint 0x0273` | `sensor_tint` |
| CINT | `0000–0005`，對應 1–6 pF | `SET sensor cint 0x0005` | `sensor_cint` |

可用 `GET sensor tint` 等指令讀回。TINT 以 PSYNC 週期計，超過 `0273` 可能降低實際幀率。APP 抽幀韌體在 30 和 60 FPS 使用相同的 TINT 範圍。舊版韌體若以感測器原生 30 FPS 模式取像，上限為 `02D6`。Toolkit 依 `LIST sensor commands` 回報的範圍檢查輸入值。

- **Connection** 位於左側功能區頂端。未連線時每秒自動更新 COM 清單，裝置插拔後會更新並保留仍存在的選擇，也可按 **Refresh** 立即更新。選擇埠後按 **Connect**；連線期間維持目前使用的埠。握手後顯示韌體版號，**Read Status** 會在右側 Console 顯示狀態。**Information / Log** 位於 Console 下方。點選左側區塊標題可收合或展開，拖曳分隔線可調整面板大小。展開 **Connection Details** 可查看串列設定，預設 115200／8N1／無流量控制。
- **Device Settings** 用來選擇群組、設定與數值，並執行 **Read**、**Write** 或 **Read All**。**Gamma** 群組可即時預覽並寫入 ISP CFG。舊韌體未提供曲線控制時只顯示原本的即時開關。**Shutter → Position** 控制快門，**Read** 更新 GPIO 狀態。**Maintenance** 提供 **Restart Liveview** 與 **Firmware Update**。USB 重新列舉後，按 **Refresh** 再連線。
- 寫入 **NUC** 或 **Static BPR** 遭拒或逾時時，Toolkit 自動重讀裝置保存值並提示原因。NUC 開啟失敗請檢查校正表，Static BPR 寫入失敗請確認 RAW 擷取是否已結束。上傳 Application CFG 若出現 `CFG_INVALID_SETTING`，請檢查檔案格式、設定值及上下限。裝置保留原檔。
- **Serial Terminal → Device Settings → BPR** 提供 **Static BPR** 與 **Runtime BPR**。選好一項後按 **Read** 讀取，選擇 **On** 或 **Off** 後按 **Write** 即時套用並保存至裝置 CFG。每個開關分別寫入。
  - **Static BPR** 只切換 `dpc_table.bin` 的補點，保留已建立的動態表。
  - **Runtime BPR** 開啟後，下一次成功的 FFC 或 FFC Shading 會建立動態表並開始修補，即使 Static BPR 關閉也有效。關閉 Runtime BPR 會立即清除動態表，單獨關閉 FFC 補償則保留動態表。
  - 兩者皆開時，重疊座標只補一次。要完全停止補點，請將兩者都設為 **Off**。舊韌體的 `bpr_correction` 未標示 `"scope":"static"` 時，仍顯示 **BPR Correction** 總開關。若韌體未提供 `runtime_bpr_enable`，則隱藏 **Runtime BPR**。
- **Serial Terminal → Device Settings → Weighted Mapping → Adaptive Gain Target Span (Gray)** 設定輸出目標跨度（1～255，預設 160）。支援新版韌體時按 Read All 讀取，調整後按 Write 保存。開啟 Adaptive Gain 才生效。舊版韌體未回報此欄位時會隱藏。
- **Device Settings → Contrast (AGC)** 提供 **Weighted Mapping** 與 **Percentile Linear**。兩者的預覽均固定使用 ISP Tone Curve。Weighted Mapping 固定採用相鄰區間加權，開啟 Adaptive Gain 時一律執行 LUT Redistribution。連線舊版韌體時會略過已移除的兩個 LUT Apply Mode、Gray Distribution 與 LUT Redistribution 開關，其餘設定仍可讀寫。按 **Write** 將設定儲存至裝置 CFG。
- **Weighted Mapping → Hot Memory** 由支援的韌體提供。On 會記住實際高溫區，離開後維持 3 秒，再用 10 秒衰減。熱源回來會抵消補償。Off 清除記憶並使用原本曲線計算。按 **Write** 保存，按 **Read** 確認。
- **RAW Capture to PC** 提供 **Snapshot** 和 **Recording**。兩者都可選 **Original RAW**、**Corrected RAW** 或 **AGC Output RAW**。Snapshot 另可選 **All available stages**。Recording 預設為 **Corrected RAW**，選好階段與目標張數後按 **Start Recording**。**Stop** 會等待當前傳輸的一張完成。
- **Calibration** 提供 BPR、NUC、手動 FFC 和 FFC Shading。支援的 533 韌體可用 **Run FFC + Save RAW**，將實際用來校正的四組 Original 和 FFC 輸入 RAW 存到同一個結果資料夾。執行 **FFC Shading** 前先對準均勻黑體。
- **File Transfer** 提供 CFG、DPC、NUC K/B 和 FFC Shading 的上傳與下載。
- **Temperature** 在 Sensor ADC、VTEMP_D、Lens Temp 各有一個 **Read**，依序送出 `GET sensor temperature`、`GET sensor vtemp`、`GET lens temperature`。需要 API 2 與各自的 `sensor_temperature`、`sensor_vtemp`、`lens_temperature` 能力。讀值以 °C 顯示至小數四位。失敗或逾時只更新該通道。
- **VTEMP_D** 是感測器本身的數位溫度，滑鼠停在讀值上可查看樣本幀數和最新一幀的時間差。舊韌體未提供此能力時按鈕會停用。若回覆 `VTEMP_UNAVAILABLE`，請確認 Liveview 已啟動、ATTO640 驅動的模式訊息顯示 `RX 648x480`，且最近一秒內有至少 4 個有效幀。讀取不會切換 TDC 的溫度來源。

RAW 沿用全域 output root，預設保存到 `Thermal_RAW_Results/virtual_com/<timestamp>/`，包含 RAW、`manifest.json` 與每檔 metadata 的 `frames.jsonl`。底部的 **Open Last Result Folder** 會開啟最近成功收到 RAW 的資料夾；只連線或讀設定不會建立結果資料夾。

**Serial Terminal → Calibration** 的三種校正方式如下。

| 按鈕 | 黑體取樣 | 更新裝置上的檔案 |
|---|---|---|
| **Calibrate NUC + BPR** | 每個溫點各取指定張數，兩點平均圖共用同一份遮罩 | `K_q7.bin`、`B_x8.bin`、`dpc_table.bin` |
| **Calibrate NUC** | 與聯合校正相同，遮罩只用於計算 K/B | `K_q7.bin`、`B_x8.bin` |
| **Calibrate BPR** | 每點 2～64 張，使用兩點平均圖與 Low 逐像素時間雜訊 | `dpc_table.bin` |

**第一次從舊判定切換時，建議先執行 Calibrate NUC + BPR**，同步重算 K/B 和補點表。單獨更新 BPR 可能使舊表中設為 K=128、B=0 的像素不再補點，卻仍缺少校正。日後可依需要分開更新。

啟動 Liveview，開啟 **Calibrate NUC + BPR** 或 **Calibrate NUC**，在 **NUC Parameters** 設定 **Average Frames per Point**。預設每點 32 張，保留已儲存的張數。聯合校正限 2～64 張，單獨 NUC 可選 1～64 張。只取 1 張時無法估算時間雜訊，視窗會提示略過該項。不需先做 BPR。請搭配在 `HELLO` 宣告 `nuc_unpatched_raw:true` 的韌體。按 **Start Calibration** 時，Toolkit 保存張數並固定本次使用的 **Calibrate BPR** 門檻。黑體穩定後依序按 **Capture Low** 與 **Capture High**。

三種流程共用靜態 BPR。使用未補點、未經 NUC 的 Original RAW 計算 Low 和 High 平均圖，保留浮點精度。下表列出預設門檻，各項取聯集，重疊座標只算一次。

| 項目 | 判定 |
|---|---|
| Dead / Saturated | RAW12 的 Low 平均值 ≤ 25 DN，或 High 平均值 ≥ 4070 DN。其他位深依上下限距離等比例換算。 |
| Temporal Noise | 每個像素在全部 Low 影格的母體標準差，大於全圖這些標準差的中位數 × 4.5。 |
| Responsivity | 每個像素的 `Δ = High − Low` 除以全圖有效反應平均值，低於 70% 或高於 140%。剛好 70% 或 140% 仍視為正常。 |

全圖反應基準先排除 Dead / Saturated 與 Temporal Noise，依剩餘 Δ 的中位數判斷正負方向，再取同向、非零 Δ 的平均。中位數為零或沒有可用像素時停止校正，請檢查黑體溫差與覆蓋範圍。

遮罩包含各項異常、零反應與反向反應的聯集。下列公式的 `mean` 只統計未遮罩像素，遮罩位置直接使用 `K_q7=128`、`B_x8=0`。裝置確認 K/B 已保存、載入並開啟 NUC 後，視窗顯示遮罩數量。**Calibrate NUC** 只上傳 K/B，保留 BPR 開關及 `dpc_table.bin`。若要同步更新補點座標，請選 **Calibrate NUC + BPR**。

**Calibrate NUC + BPR** 需配套韌體宣告 `nuc_bpr_calibration:true`。同一次 Low／High 取樣完成後，Toolkit 將用於 K/B 的遮罩直接編成 DPC 表，以一次傳輸更新三個檔案。這會取代舊補點表，偵測到 0 點時也會寫入空表。超過 4,095 點會中止整次校正。裝置啟用 NUC 並保留 BPR 開關，若 BPR 原先關閉，需開啟後 Liveview 才會補點。

NT533 使用 Q7 增益與 1/8 DN 的有號加法偏移。以 Float64 計算每個像素的理想增益 `g = 128 × (mean(High) - mean(Low)) / (High - Low)`。用 PCG64 固定種子 533 依列產生均勻亂數，依照小數部分的機率選擇相鄰整數，產生固定 K 表。例如 g 為 128.3，大約 30% 的同類像素取 129，其他取 128。每幀不需重新抽取。

令 `M = (Low + High) / 2`，製表時以 `B_x8 = round(8 × mean(M)) - floor(M × K / 16)` 對齊中點。533 先計算 `(RAW × K) >> 4`，再加上 B_x8。乘積位移後和加法後分別限制在 UINT16 範圍。輸出 18060 代表 2257.5 DN。

升級時請使用支援 `nuc_kb_x8` 的配套韌體。舊版 `K.bin` 與 `B.bin` 無法直接使用。請重新執行兩點校正，或用原始低高溫 RAW 重算後上傳。之後重新執行 FFC。使用 FFC Shading 時請重新校正，新 profile 為 `0x05330003`。

當 NUC 實際啟用時，Corrected 和 FFC Input 的 RAW 檔名含 `_x8_`，每 8 格代表 1 DN。Original 和 AGC Output 維持原單位。Image Algorithm Compare 會依新版檔名辨識 ×8，保留完整取樣值，使用 P1/P99 時不需先右移。

開啟 **Calibration → Calibrate BPR**，在 **BPR Parameters** 調整張數、低溫（預設 25 °C）、高溫（預設 50 °C）、RAW12 上下限、反應度下限／上限與時間雜訊倍數。按 **Default** 恢復預設值。單獨 BPR 的張數預設為每點 32 張，和 NUC 的張數分開保存。三種流程共用此處的溫度及門檻，離線 **Setting → Bad pixel calibration** 另存一組。

連上支援擷取的 533 韌體後，按 **Start Calibration**，待黑體穩定再依序擷取 Low 與 High。Toolkit 保存兩組 Original RAW 和報告後自動上傳 `dpc_table.bin`。0 點會取代現有表，超過 4,095 點只留報告，不上傳。支援即時載入的韌體會在存檔後重新載入 DPC。

BPR 報告的 `Static mask` 工作表列出正式座標與觸發條件。`Legacy comparison` 以 Low／High 第一張和整組 Low 的標準差重算舊法 DC、局部反應度、NETD，僅供比對，結果不併入靜態遮罩。`calibration_summary.json` 記錄來源、門檻、各項數量及新舊重疊數。匯出的 `temperature_a.raw` 與 `temperature_b.raw` 是四捨五入後的 UINT16 平均圖，重算應使用原始影格。

開啟 **Calibration → Calibrate TDC**，選擇 **Sensor** 或 **Lens**。固定黑體溫度，調整所選元件至低溫後按 **Capture Low**。低溫取樣完成後同一按鈕會切換為 **Capture High**，待高溫時再按第二次。每個溫點擷取 4 張 Original RAW，並顯示 Sensor／Lens 的平均溫度。Toolkit 算出所選元件的逐像素溫漂係數並自動上傳。Liveview 套用各自已啟用且有有效表的元件。

在 **Device Settings → TDC**，可分別調整 Sensor／Lens 的補償開關和參考溫度。切換開關或參考溫度後，背景更新完成時會在影格間套用。

在 BPR 或 NUC 子視窗按 **Cancel** 或 **Close** 關閉時，Toolkit 也會保存已修改的有效參數。下次開啟會帶入這些值。

按 **Write** 寫入單一 CFG 設定後，Toolkit 會用裝置回覆的值更新該欄位。切換 **Video Output** 或 **Image Source** 時，會再查詢 `GET liveview status` 確認目前輸出。啟用 Weighted Mapping 或 Percentile Linear 時，韌體會關閉另一種 AGC 模式，Toolkit 會重新讀取整份設定以同步兩個開關。

手動按 **Read All** 或在 Console 送出 `LIST system settings` 會刷新 **Device Settings**，並在 Console 逐行顯示 CFG 項目與儲存值。`LIST <module> settings` 只在 Console 顯示指定模組。Gamma 的預覽與儲存值會顯示於 Gamma 群組，也可用 `GET gamma value` 查詢。

接收由 `QSerialPort.readyRead` 事件驅動，binary frame 依長度與 CRC 分離，RAW 不送進文字解碼器。磁碟工作在固定大小背景佇列執行。每張完成 sequence／長度／CRC 檢查、flush/fsync、RAW rename 與 metadata 保存後，才回 ACK OK。未完成檔用 `.raw.part`，失敗清理並回 ERROR；不覆蓋既有檔案。20 秒沒有 RAW／完成事件會中斷連線，須重連 COM。控制用 timer 僅處理逾時及擷取期間的 STATUS 更新，沒有接收 polling。

計數是 PC 已完成且裝置收到 ACK 的張數；忙碌時會跳幀，無固定錄影 FPS 保證。保留完整 little-endian UINT16 container，傳輸不會額外 shift 或裁成 12-bit。**Corrected RAW** 是校正後、AGC 前的資料。啟用 Weighted Mapping 或 Percentile Linear 時，才可擷取 **AGC Output RAW**。

以 **Enter** 或 **Send** 傳送時固定以 CRLF（`\r\n`）結束一行。`HELLO` 可做 legacy echo 測試。Console 的 GET／SET／EXEC／LIST 與 FILE 指令會自動加上 request ID；舊 Application 語法會先正規化再依握手版本選擇 wire 格式。TX 表示實際已排入傳送的文字，完成狀態可從回覆、EVENT 或 SAVED 確認。動作逾時後先查 `GET system status` 再決定是否重試。

```text
GET weighted_mapping hot_memory_enable
SET weighted_mapping hot_memory_enable 1
GET weighted_mapping clip_limit
SET weighted_mapping clip_limit 2.3
SET percentile_linear percentile_low 1
GET gamma enable
SET shutter state OPEN
GET sensor temperature
GET sensor vtemp
GET lens temperature
EXEC raw SNAPSHOT all
EXEC raw RECORD corrected 30
EXEC nuc CAPTURE LOW
EXEC ffc RUN RAW
EXEC firmware ENTER DFU
LIST system modules
```

一般格式是 `GET <module> <parameter>`、`SET <module> <parameter> <value>`、`EXEC <module> <operation> [arguments]`、`LIST <module> settings|commands`。CFG key、FILE 交易、RAW ACK、Binary Header 及 CRC32 保持原格式。NUC／BPR／FFC／DFU 的取消、逾時與完成判斷依解析後的操作種類管理。

**File Transfer** 的 **Application CFG** 和 **ISP CFG** 上傳上限為 2 MiB，收到 **Saved** 後可用 **Restart Liveview** 套用。**DPC (dpc_table.bin)** 使用 16,384 bytes 的 Novatek SIE 表，保存至 `/mnt/userdata/thermal_op/dpc_table.bin`。保存 CFG 或 DPC 時會保留舊檔為 `.bak`。

選擇 CFG 或切換 **File Type** 時，Toolkit 會依檔案內容辨識類型。**Application CFG** 須包含至少一個可辨識的設定鍵（如 `fps`、`tdc_sensor_enable`），且不含區段標題。**ISP CFG** 須在 `[INFO]` 區段包含 `sensor`、`isp_version` 或 `iq_version` 其中一項。類型選反、格式混用或無法辨識時，**Send File** 會停用，仍可使用 **Receive File**。送出前會重新讀取並檢查檔案。

選 **NUC K/B (K_q7.bin + B_x8.bin)** 時，分別選擇 NT533 的 Q7 K 表與 B offset 表。每份 614,400 bytes。兩份檔案一起傳送並在 SoC 成對保存。使用支援即時載入的韌體時，DPC 和 NUC 表存檔後會載入正在運行的 Liveview，並保留各自的校正開關狀態。**Loaded into Liveview** 表示裝置已回報載入成功。舊版韌體和載入失敗時，Toolkit 會顯示相應的重新載入方式。

在 Windows 開啟 **Maintenance → Firmware Update**。首次使用預設載入 Toolkit 目錄下的 `dfu_nt98533/dfu_image`。用 **Browse** 選定資料夾後，Toolkit 會保存路徑，重開程式後仍會載入該位置並驗證套件。Toolkit 讀取上一層的 `dfu.cfg` 和 `dfu-util-static.exe`，顯示版本及選取的分割區。**Update Mode** 預設為 **App Only (rootfs)**，只寫入包含主程式的 `rootfs.squash.bin.raw`；選 **Full Update (dfu.cfg)** 則更新套件 `dfu.cfg` 中啟用的全部分割區。切換模式會立即更新檔案清單，不會修改 `dfu.cfg`。按 **Update Firmware** 後，533 經 Virtual COM 接收重啟指令，切換成 USB DFU。Toolkit 確認 COM 消失及 DFU 出現後，用同一條 USB 線逐項寫入。完成後，533 重啟並可重新連線 Virtual COM。

更新進度依 DFU 回報的已傳輸位元組數即時顯示，單檔 App 更新也會在傳輸期間持續更新；多檔更新按各檔案大小累計，版本標記與重啟指令完成後才顯示 100%。

此功能需要板上的 SPI NOR U-Boot 支援 `dfu_update_flag` 與 `update_done`，且 Linux 已安裝 SDK 的 `fw_setenv` 與 `fw_env.config`。現有 `dfu.cfg` 的 `uenv=0` 支援自動重啟。更新 uenv 請使用現有 DFU 工具的操作流程。

在 **File Transfer** 選 **FFC Shading (ffc_shading.bin)**，可用 **Receive File** 備份，或用 **Send File** 還原。檔案共 614,432 bytes，包含校正檔頭及校驗值。533 會在驗證後保存，並依現有 FFC Shading、NUC 及 TDC 設定套用。

備份 TDC 表時，在 **File Transfer** 選 **Sensor TDC (DCC_value.bin)** 或 **Lens TDC (LC_value.bin)**，直接按 **Receive File**，不需先選 PC 檔案。Toolkit 會驗證檔案長度、CRC32 及係數範圍。

單獨上傳 TDC 表時，在 **File Transfer** 選 **Sensor TDC (DCC_value.bin)** 或 **Lens TDC (LC_value.bin)**，按 **Browse** 選擇對應的 `.bin` 後按 **Send File**。每張表為 640×480 little-endian float32，共 1,228,800 bytes。裝置驗證並保存後，Liveview 會載入該表，並依元件的補償開關決定是否套用。

**Receive File** 可下載 CFG、DPC、NUC K/B、FFC Shading、Sensor TDC 或 Lens TDC。Toolkit 驗證後存到 `virtual_com/download_YYYYMMDD_HHMMSS_<項目>`，例如 `download_20261127_165556_ffc_shading`。同名時依序加上 `_01`、`_02`。可用 **Open Last Result Folder** 開啟。

主機驗證：

```text
python -m unittest discover -s tests -p test_serial_terminal.py -v
python -m unittest discover -s tests -p test_virtual_com.py -v
```

測試使用 fake COM／暫存資料夾，涵蓋設定、自動握手、分段封包、CRC、磁碟錯誤、ACK、結果資料夾及關閉釋放；實體 USB CDC、吞吐量與板端長時間錄影仍需實機驗證。

## 程式結構

`NUC Calculate` 和 `NUC_Analyze` 預設選用 **NT533 Q7 / B ×8**。使用 640×480 的原生低溫與高溫 RAW，輸出 `K_q7.bin`、`B_x8.bin` 和高溫校正結果。分析時選擇 K 會配對同目錄的 B，另選未校正的 RAW，按 Save 匯出 `corrected_nuc_x8.raw`。校正結果使用 UINT16，每格 1/8 DN。

選擇 **Novatek QN** 時，`NUC Calculate` 的 `N (K fractional bits)` 可選 0～15，預設 8。
K 以 uint16 little-endian 儲存，實際增益為 `K / 2^N`：N=8 產生 Q8（1 倍為 256），
N=14 產生 Q14（1 倍為 16384）。B 為 signed int16 little-endian DN，計算、校正預覽與
`high_nuc_corrected.raw` 都使用所選 N：`clip((K * (Input - B)) >> N, 0, Bit Depth Max)`。
K 超過 65535 時沿用裁切處理，介面顯示增益上限，`nuc_summary.txt` 記錄 N、格式與裁切像素數；
Q14 最大增益約 3.99994。無效像素使用 K=`2^N`、B=0。
載入產生的 `pointN_K.bin`／`pointN_B.bin` 至 `NUC_Analyze` 時，須設定相同 N；
BIN 本身不含 Q 格式資訊。板端也須使用對應的 shift 與 K 格式。

`Calibration > Bad pixel calibration` defaults to **Static BPR**. Select separate Low and High
folders of uncorrected RAW/BIN frames with the same resolution, bit depth and frame count
(2–64 per folder, 32 recommended). Set the two temperatures and run. This uses the same
static detector and reports as Serial Terminal. Match the thresholds in **Setting > Bad pixel
calibration** when comparing online and offline results. Keep the source folders for replay.

Choose **Legacy** for the previous DC Level, local Responsivity and optional NETD workflow.
DC-only needs RAW A; B and temperatures are not required. Responsivity needs A/B;
NETD additionally needs temperatures and a temporal folder. Unused inputs are disabled.
Input A/B: uniform blackbody captures at different temperatures, headerless little-endian
uint16, without BPR/NUC/AGC. Resolution follows Setting; enter both temperatures.
DC compares A against the valid surrounding 9x9 neighbours (centre excluded):
absolute median residual > 5 times population local standard deviation.
Responsivity compares B-A against each pixel's surrounding 9x9 response median
(centre excluded, valid border neighbours): relative deviation > 5%. The 9x9 window
is fixed independently of the DC window. Equality is not flagged; if the local reference
is zero, the DN-domain threshold is zero and percentages are N/A.
NETD uses a same-temperature RAW/BIN folder (100 frames recommended, minimum 2):
population temporal std / absolute two-temperature slope, reported in mK.
Absolute deviation from full-frame valid NETD mean > 5 times its population std is flagged;
zero/opposite response slopes are flagged separately by NETD. Thresholds and DC window
are editable. These slide criteria identify candidates, not proof of permanent failure.
Run exports the union of enabled masks, per-point method labels and measurements in
`bad_pixel_coordinates.xlsx` (DC Level / Responsivity / NETD worksheets), parameters/source list/counts in `calibration_summary.json`,
and a 16,384-byte Novatek SIE `dpc_table.bin` (maximum 4,095 points; no truncation).
Both input RAWs and all temporal input frames are preserved in the result folder.
Invalid inputs are rejected before export. Above 4,095 candidates, preview, all input RAWs,
Excel and statistics are still saved; only dpc_table.bin is skipped. Summary JSON/TXT
records the skip reason, per-method counts, union percentage and method overlaps.

Percentile Tone Mapping 與 Image／UVC 的 `Percentile Auto Contrast` Enhancement 提供
`Gain Limit (Gray / DN)`：0.0～4.0、步進 0.1，0.0 為 Off。當原本 `255 / (High DN - Low DN)`
超過上限，降低線性拉伸斜率，保留中位 DN 原本的亮度與百分位範圍外的裁切，不再拉滿 0～255。
小數限制在 8-bit 取整數前生效；Tone Mapping 使用原始 DN，Enhancement 使用前一步的 8-bit 灰階。
參數 `percentile_gain_limit` 會隨 Save 寫入 `pipeline.json`，Reset 恢復 Off。

靜態影像的 Image Quality 使用 Gradient、Entropy、C_global、C_local、TMQI，
取代舊的加權總分；UVC 已移除評分，保留預覽、擷取、錄影與一般統計。參考影像需求與公式見
[品質指標說明](html/image_quality_guide.html)。打包時需包含整個 `html/` 資料夾。

Image Algorithm Compare 的 Histogram-weighted mapping 提供 `Weighted Mapping Grid Size`：
`1` 保留全圖映射，`8` 代表 8×8 格。Grid 大於 1 時，各格獨立計算 clipping、亮部百分位與權重，
再以雙線性插值混合相鄰四格的 LUT。無法整除的尺寸以邊緣像素補齊，輸出維持原圖大小。
Save 的 `histogram_weighted_intervals.csv` 在分區模式包含從 0 起算的 `tile_y`、`tile_x`；
比率代表各格插值前的映射，`pipeline.json` 同時記錄 Grid、插值方式及各格計算資訊。

`Histogram Bins` 可切換 `Native (1 bin per DN)`（預設）與 `1024 bins`。
RAW14 使用 1024 格時，每 16 個 DN 共用一格做 Clip、Redistribution 與 Bright Weight 統計。
曲線插值回原始 DN 後再轉為 8-bit，Gain Limit 仍以 Gray／原始 DN 計算。
若不同 DN 全落在同一格，使用該影像 Min/Max 的線性曲線。輸入本身少於或等於 1024 階時，沿用原有格數。
Save 的 `pipeline.json` 記錄選項與實際格數，1024-bin CSV 的權重投影到各原始 DN 區間。

`Gain Limit (Gray / DN)` 以 0.1 為步進，預設 2.0，0.0 表示 Off。設定值可超過 4.0，最高可記錄至 429496729.5。有效斜率達到 255 時，8-bit LUT 已沒有超過上限的灰階增量。
Weighted Mapping 的順序為 Clip／Redistribution → Bright Weight → 建立 LUT／Automatic Clip 混合 → Gain Limit。
Bright Threshold Percentile 由 Clip／Redistribution 完成後的直方圖重新計算對應 DN（Grid > 1 時各 tile 分別計算）。Bright Weight 再調整亮部區間權重，正規化建立 LUT。Gain Limit 最後限制 LUT 每增加 1 DN 的灰階增量，並以限幅前、原始像素分布的較低中位 DN 亮度為基準。
限幅後不再拉滿 0～255。Gain Limit 關閉時保留未限幅的 LUT；空影像／手動模式的單一 DN 沿用零輸出。
Grid 大於 1 時，每格獨立限制再插值；此限制不保證跨格像素亮度差，也不限制後續 Enhancement。
變更立即更新預覽，Reset 恢復 2.0；Save 的 `pipeline.json` 記錄 `histogram_weighted_gain_limit`，
CSV 的 `before_gain_output_span` 表示 Bright Weight 與 Automatic Clip 混合後、限幅前的增量，`final_output_span` 表示限幅後的最終增量。
`before_bright_weight`／`adjusted_weight` 表示亮部加權前／後的直方圖區間權重；比例欄位為各自正規化的比較值，實際輸出以 LUT 欄位為準。
第一輪黑體實驗可用 Grid 1，關閉後續 Enhancement，再比較 Off／1／2／4。
小數增量先以十分之一灰階累加，最後四捨五入為 8-bit 整數輸出；因此 0.5 的限制在取整數後
仍可能出現 1 Gray 的跳動。
CSV 的 `limited_output_span_before_rounding` 是 Bright Weight 後、取整數前的限幅增量，`final_output_span` 則是最終整數 LUT 差。

Image Algorithm Compare uses Histogram-weighted mapping as the initial Tone Mapping.
Add `Background + Large Scale (SoC Reference)` in the 8-bit Enhancement Pipeline
for background brightness and optional large-scale detail adjustment. This stage
uses only the preceding 8-bit output and does not repeat Weighted Mapping.
Gamma remains a separate optional enhancement step.

- 預設 Background Low / High Percentile 為 P10／P90，Target Median Gray 為 128。
- Background Output Span 預設 120，Maximum Gain 預設 1 Gray／輸入 DN。
- `G = min(Maximum Gain, Output Span / max(P_high - P_low, 1))`。
- 基本映射使用 `Target Median Gray + (input - P50) * G`，加上大尺度對比後才捨入並限制到 0～255。
- Low 必須小於 50、High 必須大於 50；均勻影像映射到目標灰階。
- 百分位只估計增益，不直接切除尾端。增益上限及 0／255 飽和可能縮小實際背景跨度。
- 沒有物件辨識或時間平滑；小面積熱源影響通常較小，大面積熱源仍會改變統計。
- 背景統計使用前一步的 8-bit 輸出；若前一步為 Weighted Mapping，就使用其輸出灰階計算背景增益。
- Gamma 僅在 8-bit Enhancement 中提供，是否加入由使用者決定；其步驟預設值維持 1.5。
- Reset 恢復共用預設；預覽不寫檔，Save 保存映射 PNG、參數、計算結果與執行說明。

大尺度參考圖固定縮小 8 倍，以小圖 13-tap Gaussian
估計大尺度結構，再用雙線性插值加回原始像素映射；Large Scale Gain 預設 0（關閉額外增強），可調 0～8。
此版本使用 Q8／Q12 整數規則，提供 Image／UVC Enhancement Pipeline，支援 Reset 與 Save。
無降噪或時間平滑；目前為 SoC 移植參考，尚未驗證板端 FPS 或逐像素一致性。
詳細計算順序與捨入規則見 [SoC Reference 說明](docs/background_soc_reference.md)。
Background Mode also offers `Adaptive Tail + Protected Background`. Select it
as the first enabled enhancement to use native DN instead of the Tone Mapping
result; the preset sets Target 70, highlight/shadow protection on, Large Scale 0.
The existing Tone Mapping preview remains a reference and is marked bypassed in
exports. RAW16 UVC uses native DN; 8-bit streams cannot recover clipped detail.
Classic remains the default for old settings and Reset. See the
[adaptive mode details](docs/background_soc_reference.md#adaptive-tail--protected-background).

Tone Mapping and Background are saved as separate stages in `pipeline.json`.
The interval CSV describes Tone Mapping; the Background stage has its own
`step_XX_background_soc.png` and execution record. Image Enhancement starts empty.
Legacy `weighted_background` pipeline steps load as `background_soc`, preserving
only Background/Large Scale parameters; the removed Weighted parameters are discarded.

UVC 保留既有 Pipeline，可加入獨立的 Background + Large Scale 步驟，使用前一步的 8-bit 輸出。
`Histogram-weighted mapping` 與獨立的 `Background + Large Scale` 均保留；後者可選 Classic 或 Adaptive Tail 模式。
Weighted Mapping 共用預設：
Grid 1、Clip 2、Redistribution 開啟、Bright Weight 1.0（Off）、P70、Gain Limit 2.0。
Bright Weight 可直接輸入大於或等於 1 的有限數值，沒有固定上限（受浮點數可表示範圍限制）；Tone Mapping 與 Enhancement 使用相同規則。
Automatic Clip 同樣由 Setting > Weighted mapping 控制；已儲存的明確參數值載入後保留。
Weighted Gain Limit 的單位隨該組件輸入而定：Image 整合模式為 Gray／RAW DN；UVC 後續步驟為 Gray／前一步灰階。
UVC 各步參數、執行說明與結果影像由原有 Save 流程保存。

```text
main.py                      程式啟動入口與 API 匯出
thermal_toolkit/
  app.py                    建立 QApplication 與主視窗
  core/                     版本、共用常數、設定與資源路徑
  io/                       RAW／一般影像讀取、共用檔案輸出
  algorithms/               Tone Mapping、CLAHE、Fieldscale、DDE、Pipeline
  analysis/                 影像統計、空間與 UVC 時間品質分析
  reports/                  Histogram、品質 Excel、比較圖片等共用匯出
  features/                 各功能頁面的介面與操作流程
    average_raw/            Average RAW Folder
    nuc/                    NUC Calculate、NUC_Analyze
    high_low/               High / Low Analyzer
    temporal_drift/         Temporal Drift Analyzer
    bpr/                    BPR Bad Pixel Marking
    image_statistics/       Single Image Statistics
    dual_image/             Dual Image Compare
    image_algorithm/        Image Algorithm Compare
    single_uvc/             Single UVC Statistic
    dual_uvc/               Dual UVC Compare
    uvc_algorithm/          UVC Algorithm Compare
  ui/                       主視窗、共用控制項、視窗、樣式與設定介面
  uvc/                      相機列舉、擷取、處理、錄影、影格緩衝
tests/                      演算法、模組整合及離屏 GUI 測試
html/                       HTML 說明文件（quality_score_guide.html）
docs/architecture.md        模組責任、依賴方向與維護指引
```

各功能通常由 `page.py` 負責建立頁面及處理操作；較大的功能另分 `analysis.py`、`export.py`、`worker.py` 或 `recording.py`。詳細對照見 [架構說明](docs/architecture.md)。

`docs/toolkit_settings.json`、`html/quality_score_guide.html` 和預設的 `Thermal_RAW_Results/` 以原始碼根目錄為基準；打包後仍使用 EXE 所在目錄及封裝資源位置，說明文件保留 `html/` 子目錄。

## 驗證

```powershell
python -m unittest discover -s tests -v
```

測試使用暫存目錄及離屏 Qt，不會開啟實體相機。演算法快照涵蓋重構前的 18 組 Tone Mapping／Enhancement 輸出；若日後刻意修改演算法，需同步審查對應測試基準。

目前工作目錄未保留 PyInstaller spec；日後打包以 `main.py` 為入口，並在 spec 的 `datas` 加入 `('html', 'html')`。這次結構整理沒有變更版本號或產生 EXE；實體 UVC 與打包版本需另外驗證。


## Weighted mapping Automatic Clip

`Setting > Weighted mapping` provides automatic Clip and four editable thresholds:
Range THL/THH = 75/350 and Standard deviation THL/THH = 18/121.
Range is P99 minus P1; standard deviation uses all input pixels (`ddof=0`).
Each statistic is normalized between its own THL/THH and clamped to 0..1.
Ratio Combination selects MIN (default), Average, or MAX of the two normalized ratios.
The selected ratio controls `Clip = 20 + ratio * (2 * pixels / UniqueLevels - 20)`.
For small tiles whose Clip max is below 20, the lower endpoint is bounded by Clip max.
The resulting px/bin cap is rounded to an integer (minimum 1).

Automatic Clip is enabled by default in the application and overrides the manual
Clip field, without changing its saved value. Disable it to restore manual clipping.
Redistribution, Bright Weight and the existing final-LUT Gain Limit remain separate controls.
Grid > 1 measures each padded tile independently. Thresholds are in input DN units;
Later UVC pipeline steps use their preceding 0..255 image, so adjust thresholds accordingly.
Apply updates Image previews and the running UVC pipeline, and saves the settings in
`docs/toolkit_settings.json` under `weighted_mapping`. THL must be smaller than THH.
Reset to Default restores the four thresholds; Apply commits the reset.
Explicit Save includes `weighted_mapping_settings` in Image/UVC `pipeline.json`;
interval CSV calculations use the same active automatic Clip settings.


Weighted mapping redistribution fills only originally populated bins below the cap;
excess that cannot fit is discarded. In automatic mode the selected ACI ratio also
blends the fixed-domain linear LUT and the weighted LUT before final Gain Limit:
`LUT = round((1 - ratio) * DN * 255 / input_max + ratio * weighted_LUT)`.
Ratio 0 uses fixed linear mapping (RAW14: `round(DN * 255 / 16383)`), including
constant frames; ratio 1 retains full Weighted mapping. Intermediate ratios blend
both LUTs per tile. For later UVC steps on 0..255 input, ratio 0 is identity mapping.
Bright Weight modifies the weighted component only. Disabling automatic Clip
preserves manual Weighted mapping behavior. Saved LUT columns and pipeline
mapping details include the blended output; interval weight ratios describe
the weighted component before blending.

`weighted_mapping.ratio_mode` persists the Ratio Combination as `min`, `mean`, or `max`.
Older settings without this key use MIN. Apply refreshes the calculated explanation
and processing; Reset restores MIN. The final LUT Gain Limit remains independent.

Weighted mapping also supports `Parameters` in Settings: two parameters (the existing
Range + Standard deviation, default), or one parameter `(P99 - P1) / mean`.
Single mode uses the mean of all pixels in each tile, with independent dimensionless
THL/THH (defaults 0/1), and `ratio = clamp((statistic - THL) / (THH - THL), 0, 1)`.
A zero-mean tile uses statistic 0. The existing Clip interpolation is unchanged.
Ratio Combination applies only to two-parameter mode. Switching modes retains both
sets of thresholds; Apply persists `parameter_mode` (`dual`/`single`) and
`relative_range_thl`/`relative_range_thh` with the shared Image/UVC settings.
Older settings without these fields continue to use two parameters.

Image Algorithm Compare 的 Tone Mapping 前提供 `Right Shift`，預設 `0 (Off)` 表示不右移，大於 0 時依指定的位數右移，不需勾選開關。
右移位數可依輸入位深調整。右移只改變像素值，Bit Depth 與 Tone Mapping 輸入範圍維持設定值；例如 RAW16 `>> 2` 後仍以 16-bit 的 0..65535 進行 Tone Mapping。
預覽、Save 與 mapping 區間 CSV 共用右移後資料；原始 RAW、原圖統計與參考影像保留原資料。
`pipeline.json` 的 `raw_shift` 記錄開關、設定／實際右移位數與輸入／輸出範圍。

## Adaptive Double Plateau (ADPHE 2012)

Image Algorithm Compare > Tone Mapping now uses Liang et al.,
*A new adaptive contrast enhancement algorithm for infrared images based on
 double plateaus histogram equalization* (2012), DOI: 10.1016/j.infrared.2012.03.004.
This replaces the previous engineering Double Plateau variant; the internal
`weighted_plateau` method key is retained. It is not the 2018 NCVH feedback method.

Remove zero-count bins for peak search; use complete odd-length windows and retain
centres greater than or equal to every neighbour (Eq. 4). The default window is 5,
as in the paper's experiments. Set Upper to the mean local peak count (Eq. 7),
and Lower to min(N, Upper * L) / M (Eq. 14), where N is pixel count, L is the
number of populated levels, and M = configured input maximum + 1. Clamp nonzero
histogram bins between Lower and Upper (Eq. 1); zero bins remain zero. Thresholds
retain their fractional values. Discard clipped excess; apply the inclusive CDF
(Eqs. 15-16) without subtracting CDF-min or stretching the observed endpoints.

The paper reconstructs the native gray-level domain. The toolkit first computes
floor(M * CDF), clips the endpoint to M-1, then computes floor(256 * native / M)
for its 8-bit pipeline. RAW Right Shift does not change M or configured bit depth.
For power-of-two domains of 8 bits or more, the display conversion is a right
shift of the reconstructed native result. A constant image therefore maps to white,
instead of the old engineering variant's gray 128.

The paper does not specify a result for a histogram shorter than the window or
with no complete-window local maximum. These cases use the global histogram peak;
calculation details, CSV and pipeline.json explicitly record `peak_fallback`.
Manual Upper/Lower multipliers, redistribution, interval weights, Bright Weight
and Gain Limit have been removed from this method. Loading old parameter snapshots
ignores their removed keys and uses the new ADPHE defaults.

Save retains `weighted_plateau_intervals.csv` for the export path, but its schema
is now one row per native DN: original/modified histogram, cumulative count, CDF,
native output, 8-bit output, thresholds, M, peak window, peak count and fallback.
Preview does not write reports. Other Tone Mapping methods are unchanged.

## Weighted Mapping: optional Scene Min/Max Linear Mixing

Tone Mapping > Histogram-weighted mapping now includes `Blend Linear (Scene Min/Max)`
and `Linear Percent` (0..100%, initial value 30%). The switch defaults to Off;
older parameter snapshots inherit Off and retain their previous pixel output.
The shared Image/UVC Weighted enhancement controls carry the same options; there,
the range is measured on that step's preceding 8-bit input.

When enabled, form a full-image linear LUT:
`L(dn) = clip((dn - input_min) * 255 / (input_max_observed - input_min), 0, 255)`.
Mix it with the weighted LUT after histogram clipping/redistribution and Bright Weight:
`mixed = round((LinearPercent/100) * L + (1 - LinearPercent/100) * weighted_LUT)`.
Linear Percent 0 uses the weighted LUT and 100 uses scene-Min/Max linear, before
Gain Limit. Gain Limit remains the final LUT operation and can reduce the final
output range. A constant scene has no Min/Max span; its linear component uses 128.
RAW Right Shift runs first; Min/Max is measured on the shifted input, while the
configured input bit depth/range remains unchanged. No tail rejection is added.

With Grid > 1, all tile LUTs share the full-image Min/Max. Histogram processing,
Gain Limit and median anchoring remain per tile, followed by bilinear interpolation.
When Automatic Clip is enabled, it continues to calculate the histogram clip count;
explicit Scene Min/Max Linear Percent replaces its automatic fixed-domain mapping
blend. Turning the switch Off restores that previous automatic mapping behavior.

This adds a mixing option inspired by the Boson Linear Percent discussion; it does
not reproduce the entire Boson AGC pipeline. Min/Max mapping can still amplify
noise on a narrow input range; the switch is not a denoiser.

Preview, Reset, pipeline.json, calculation details and the interval CSV use the
same parameters (`histogram_weighted_linear_blend`, `histogram_weighted_linear_percent`).

### Weighted Mapping：Balanced Background（平衡背景）

Image Algorithm Compare 的 RAW Tone Mapping，以及 Image／UVC Pipeline 的
Histogram-weighted mapping，新增 `Balanced Background（平衡背景）` 開關。
`histogram_weighted_balanced_background` 預設 `false`，舊設定缺少此欄位時維持關閉，
Reset 也恢復關閉；啟用值隨 Pipeline 參數及 Save 的 `pipeline.json` 儲存。

開啟後使用全圖背景／高溫分段 LUT（`balanced_background_v2`）：先找低溫分布群，
以該群中位數估計背景中心，避免人體占大部分畫面時全圖中位數移到人體。
分群兩側各至少 0.3% 像素且各至少 2 點，均值差至少 70 輸入 DN；
優先選擇中間至少 12 個空 DN bin 的低溫群，沒有明顯空隙則使用 Otsu 分割，
並要求群間差異解釋至少 85% 的全圖變異。沒有可信分群時回退全圖中位數。
低溫群是 DN 分布，並不保證是語意上的背景；少量異常值不作獨立群。

背景中心目標由 112 Gray 隨熱尾啟用程度最多下降到 92 Gray，上側斜率 1.2 Gray/輸入 DN。
中心以下使用平滑暗部曲線 `16 + (target-16)*exp(gain*(DN-center)/(target-16))`，
在中心銜接相同斜率，向暗端壓縮至 16 Gray，不再整段裁成 0；空輸入仍保持空輸出。
熱尾偵測採背景群中心 +40 DN、面積至少 0.3%、P99.95 超過偵測門檻至少 30 DN；
熱尾面積達 1.5% 時完全啟用。高溫 LUT 起點為背景群中心 +20 DN，
Clip／Redistribution／Bright Weight 在高溫直方圖內獨立計算，再分配剩餘灰階至 245。
Gain Limit 限制合成 LUT 斜率，固定背景／高溫起點，不再做全圖亮度補償或限制後拉滿。
Gain Limit 比 1.2 小時也降低背景斜率；0 表示關閉斜率限制。

此模式暫停 Grid 與 Linear Mixing，保留選值，關閉後恢復。計算明細和間隔 CSV
記錄實際全圖模式、分群方法／比例／切點、全圖與背景中心、暗部下限、背景目標、高溫起點與高溫段權重，預覽與 Save 共用相同 LUT。
不會自動加入 DDE，也不含時間平滑。Tone Mapping 的 DN 門檻用目前 RAW 輸入值；
Enhancement 用前一階段 8-bit 灰階值。它不是人手識別或溫度判定，
高溫目標占大部分畫面、其他感測器、溫漂／FFC 及連續影片仍需另驗證。
CSV adds the switch, percentage, global Min/Max, weighted LUT endpoints and float
linear LUT endpoints. Existing before-gain/final LUT columns describe the selected
mixture and Gain Limit. Weight ratios continue to describe the weighted component.
Reports are written only by Save.

## Multiscale Base + Detail Tone Mapping

Image Algorithm Compare > Tone Mapping 新增 `Multiscale Base + Detail`。
預設為先前 corrected RAW 原型的 balanced 參數與 `Background Lift = Medium`，
直接在原始 DN 分解亮度基底、兩個中尺度及細節，最後才轉成 8-bit 送入 Enhancement。
既有初始 Tone Mapping 選項不變。此模式不使用 tile、人物遮罩、額外輪廓銳化或時間平滑。

`Background Lift` 可選 Off / Mild / Medium / Strong。它調整合成前基底的暗部與中灰階，
基底灰階 >= 200 維持原值，落在相同灰階範圍的其他物體也會變亮。
Medium 曲線節點為 `[0,12,28,60,90,130,170,200,255]` 對應
`[0,22,48,89,115,143,170,200,255]`。此曲線後才合成細節，並依剩餘灰階空間平滑限幅。

參數包括基底亮部端點、基底直方圖 Clip 與線性比例、三個 Guided Filter 的半徑與
Epsilon、各尺度增益／幅度限制、平坦區域增益門檻及細節 coring。
Manual 模式的 Epsilon、Gate、Coring 使用目前輸入的實際 DN，增益單位為 Gray/DN，半徑為像素。
Manual 預設值依提供的 RAW DN 調整；切換 Bit Depth 或 Right Shift 不會自動縮放這些參數。
Reset Mapping Parameters 恢復 Medium 與整組原型參數。

Preview 不寫檔。Save 將參數、實際映射資訊與背景曲線存入 `pipeline.json`，並輸出
`tone_mapped_multiscale.png`、基底映射／提亮與逐層合成的五張 `tone_component_*.png`，
以及既有的最終結果與分析報表。這是空間處理，沒有單一 RAW-DN LUT，故不輸出 interval-ratio CSV。
目前屬桌面單張影像實作，未驗證目標 SOC 效能或連續影片穩定性，也不宣稱是對手的原始算法。

### Multiscale：Auto (Scene + Noise)

其他 RAW 的原始 DN 範圍可能只有幾十 DN，固定 Epsilon 會把結構一起平滑掉。
新增 `DN Mode = Auto (Scene + Noise)`，依全圖 P1/P99 與 2×2 Haar MAD 的空間噪聲代理值，
建立工作 DN 尺度，再沿用同一組多尺度處理。其參數以工作 DN 表示，實際原始 DN 門檻會顯示在
Calculated 區域並保存到 `pipeline.json`。Manual 保留原型預設及先前逐像素結果；Reset 仍回到 Manual。

Auto 使用 `scale = max(P99-P1, 32*noise_proxy, 1, (max-min)*835/65535)/835`，
工作值為 `(input-min)/scale`。835 是原型參數的工作座標跨度，並非感測器位深或輸出對比目標。
最後一項限制極端離群像素造成的工作範圍，不剪除這些像素。Auto 另為細濾波 Epsilon、
Gate 與 Coring 設噪聲相關下限，以免低對比下任意提高噪聲增益。
此噪聲代理值包含紋理、固定圖樣與量化的影響，不是感測器 NETD；Auto 仍可能放大顆粒與低頻不均勻，
不是均溫校正或時間平滑，也不保證所有場景均優於 Manual。

### Multiscale：SoC LUT Preview

`Math Mode` 預設 `Reference`，保留原來的浮點結果。`SoC LUT Preview` 使用約12 KiB的
Q15 tanh表與float32倒數表，近似後段三層增益限幅、平坦區增益與headroom合成。
不改變空間分解、Auto場景統計與基底直方圖映射，亦不等於已移植到韌體。
NumPy版本用於檢查近似畫質，不保證桌面速度更快；獨立C程式的後段量測不包含濾波成本。
選定15張RAW、Manual/Auto共30組的像素誤差最大1個8-bit灰階，參數改動後仍需重新確認誤差。

### Weighted Mapping：Brightness + Local Contrast

Tone Mapping > Histogram-weighted mapping 新增 `Brightness + Local Contrast`，Image／UVC
Enhancement Pipeline 的 Histogram-weighted mapping 也使用相同選項。預設 Off，保持既有輸出。

- Off：原本Weighted Mapping。
- Brightness Only：Weighted輸出先縮到5..211，再套Medium暗部／中灰階提亮曲線；不跑空間濾波。
- Brightness + Local Contrast (Mild)：亮度曲線加上一次Guided Filter的輸入殘差，補償限幅±32 Gray。
- Brightness + Local Contrast (Strong)：同上，提高增益，補償限幅±44 Gray。

半徑固定24像素，S=max(輸入P99-P1,32 DN)，Epsilon=max(2 DN,0.12*S)；
Mild增益=min(0.8,510/S)、Strong=min(1.2,765/S) Gray/input-DN，最終限制3..246。
沒有tanh、局部能量增益、細節coring、人物辨識或時間平滑。
Tone Mapping殘差取自當前native RAW（Right Shift之後），Enhancement則取自前一階段的8-bit輸出。

此選項沿用目前Clip、Redistribution、Bright Weight、Linear Mixing、Gain Limit與Automatic Clip設定，
不會偷偷覆寫它們。重現離線單尺度實驗請用Clip=2、Redistribution On、Bright Weight=1、
Linear Mixing Off、Gain Limit=0 (Off)，並關閉Setting中的Automatic Clip，再選Mild或Strong。
它使用全局LUT，Grid的選擇值保留但暫時旁路；不能與Balanced Background同時啟用。
Reset恢復Off，切換模式不會改掉其他Weighted參數。

Preview不寫檔。Save保存選項、有效Epsilon／增益等計算值及
`weighted_global`、`brightness_curve`、`final`三張component圖。
interval CSV的原有LUT欄位仍代表亮度／局部補償之前的Weighted LUT；新增scope與brightness欄位，
並明示`spatial_correction_included=False`。Gain Limit只限制前段Weighted LUT，不保證限制局部補償後的斜率。
此為Toolkit單張／預覽實作，未整合到SoC韌體或驗證硬體效能。

## Single UVC FPS overlay

In **Single UVC Statistic**, **Show FPS** is enabled by default and displays
the measured live preview FPS in the top-left corner of the main preview,
detached UVC window, captures and recordings.
Gray statistics and histograms continue to use the image without text.
Preview FPS in Single UVC Statistic, Dual UVC Compare and UVC Algorithm Compare
uses a rolling two-second average, refreshed every 0.5 seconds as frames arrive.
The first reading appears after about 0.5 seconds of preview; opening or
reconnecting a camera starts a fresh measurement. Each camera is measured
independently. The received-frame CSV continues to record unsmoothed interval
rates for diagnostics.
The Single UVC status also shows RX FPS and GUI skipped frames over the displayed
rolling interval (about two seconds), plus skips per second. RX counts decoded
frames delivered by capture; GUI skips are sequence gaps in the latest-frame
mailbox, not USB or device drops. Startup and reconnect begin a fresh interval.
The image FPS overlay keeps its existing preview measurement.

Dual UVC Compare checks each camera's latest frame every 10 ms. Double-click
a preview to open the comparison grid in a separate window. Both the main
page and the separate window continue to display new frames while Dual UVC
Compare is selected. The timer controls display updates, not USB capture FPS.

Single UVC Statistic wakes the GUI on frame arrival and combines pending
notifications. In Single UVC Statistic and UVC Algorithm Compare, opening
a separate video window pauses the main video preview until you minimize or
close the separate window. The Single UVC histogram works independently.
Capture, analysis and recording continue in either view.

With a detached Single UVC video or histogram, or a detached UVC Algorithm
Compare window, the preview waits for the same camera to return after a
disconnect. Dual UVC Compare reconnects each slot independently in both
the main and detached views. Other tiles keep updating while a camera is
missing or still opening. The camera list is checked every second. Reconnection
requires the original device ID, even if Windows changes the camera index.
An identical name or a reused index alone cannot identify a camera.

An interrupted recording is finalized. Capture and new recording become
available again after fresh frames arrive from all required cameras.
Use Stop to cancel retries. When viewing another Function, closing the
last detached preview for the stream also stops it.

Periodic camera enumeration runs in one background worker. Hidden Single UVC
histograms skip rendering while statistics and recording continue. Capture
and recording exports force an up-to-date histogram.

The AVI uses the FPS reported by the camera backend, or the measured preview FPS
at the start of recording if the backend has no valid FPS. The fallback is 30 FPS
if the preview has not measured a valid rate yet.
