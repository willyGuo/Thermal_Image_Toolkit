# Background + Large Scale — SoC Reference v1

這是之後 SoC 移植的整數計算基準，尚無板端逐像素一致性或 FPS 驗證。
Image Tone Mapping defaults to Histogram-weighted mapping. Background adjustment
is a separate `Background + Large Scale (SoC Reference)` (`background_soc`)
enhancement step in Image/UVC. Classic mode consumes the preceding 8-bit stage
output and does not run Weighted Mapping. Adaptive Tail mode uses native DN as
the first enabled enhancement, replacing Tone Mapping. Gamma remains optional.
Image Enhancement starts empty; add Background when desired.
Old `weighted_background` pipeline steps migrate to `background_soc` and retain
only Background/Large Scale settings.

## 預設與流程

- P10／P90、目標中位灰階 128、背景跨度 120、基本增益上限 1。
- Large Scale Gain 預設 0，可調 0～8；0 關閉額外的大尺度項並跳過參考圖計算。
- 固定縮小 8 倍；640×480 產生 80×60 參考圖。
- 原始像素參與基本映射；僅建立參考圖時限制數值在百分位上下限。
- 無降噪、無時間平滑；Gaussian 僅估計額外的空間對比項。

```text
原始 DN → 直方圖 → P_low／P50／P_high → 基本增益
   ├──────────────────────────────→ 基本映射
   └→ 百分位限制 → 8×8 平均 → 小圖 Gaussian → 插值放回 → 額外對比
基本映射 + 額外對比 → 捨入 → 限制到 0～255
```

## 整數規則

1. 輸入裁切到 `0..input_max`，轉成整數 DN；統計使用原始尺寸影像。
2. 百分位支援 0.1% 步進。以直方圖累積計數查詢排序位置，線性插值到 Q8：
   `rank=(N-1)*percentile_tenths`，排序 index 為 `rank//1000`，插值餘數為 `rank%1000`。
3. DN、目標灰階、增益、額外增益皆用 Q8；非負參數量化到最近的 1/256。
4. `G_Q8=min(MaxGain_Q8, round(Span_Q8*256/max(P_high_Q8-P_low_Q8,256)))`。
5. 基本項：`Base_Q8=Target_Q8+round((DN*256-P50_Q8)*G_Q8/256)`。
6. 參考圖：將 `DN*256` 限制到百分位 Q8 範圍；右／下邊界複製補齊至 8 的倍數。
   每 8×8 區塊加總後除以 64，保留 Q8。小於 8 的影像也用相同邊界補值規則。
7. Gaussian 使用水平、垂直兩次一維計算，每次完成後除以 4096 並捨入；邊界複製。
   固定 13-tap Q12 係數、近似小圖 sigma=2，總和為 4096：
   `[9,36,111,266,496,722,816,722,496,266,111,36,9]`。
8. 以 Gaussian 小圖的中位數為額外對比中心；偶數筆取兩個中央 Q8 數值的平均後捨入。
   因中心取自小圖，結果不要求與先前全解析度 Gaussian 實驗完全相同。
9. 插值以像素中心對齊，原圖座標 x 對應小圖 `x_q8=((2*x+1)*128)//8-128`，y 相同。
   使用 floor 分解整數 index 與 `0..255` 權重，index 超出邊界時複製邊界。
   先做 X 插值並捨入，再做 Y 插值並捨入，皆保留 Q8。
10. 額外項：`Extra_Q8=round((Large_Q8-MedianSmall_Q8)*ExtraGain_Q8/256)`。
11. 輸出：`clip(round((Base_Q8+Extra_Q8)/256),0,255)`。

所有除法均「四捨五入，剛好一半時遠離零」，負值不能直接用 C 預設整數除法替代。
乘法與加總使用至少 signed 64-bit；尤其 16-bit DN 的 Q8×Q12 累積不可使用 32-bit。
Large Scale Gain 為 0 時可跳過參考圖計算，但基本項仍遵守此定點版本的規則，
半階捨入使用遠離零的規則，而非 ties-to-even。

## 驗證與限制

`tests/test_soc_large_scale.py` 以獨立 Fraction／純量運算核對奇數尺寸、單列／單行、
65535 DN、邊界、增強量 0／2／4，並驗證 Image、UVC、Reset、預覽與 Save。
Image Save 的 `pipeline.json` 包含 `background_soc_q8_v1`、實際增益 Q8、核係數、參考圖尺寸與捨入規則；
整合模式放在 `tone_mapping.calculated.background` 中。UVC 保留既有 `pipeline.json`。

整合模式中 Grid=1 且 Large Scale Gain=0 時，從 RAW 直方圖與 Weighted LUT 累積 256-bin
輸出直方圖，取得相同背景百分位與增益，再合成 `BackgroundLUT[WeightedLUT[DN]]`。
背景 Q8 捨入與飽和保留，未把背景參數改到 RAW DN 域。
這條路徑不需要產生整張中間影像；Save 要求組件分析圖時才額外生成。

本 Python 參考版本使用 NumPy int64 陣列，方便核對；其記憶體與耗時不代表最佳化 C 版本。
實際移植可用行緩衝減少暫存，但必須維持上述計算順序與邊界／捨入規則。
此方法可能增加陰影、低頻不均勻或光暈，且保留原有細小顆粒。


## Adaptive Tail + Protected Background

In the Background Mode control select `Adaptive Tail + Protected Background`.
Selecting it applies the tested preset: Target Median Gray 70, Output Span 120,
Maximum Gain 1, Protect Highlights / Shadows enabled, Large Scale Gain 0.
New stages and Reset retain Classic defaults for compatibility; choose Adaptive
Tail explicitly. Switching/loading a saved mode never silently overwrites its
saved numeric parameters; choosing the mode interactively applies the preset.

Place this step first among enabled enhancements. In Image Algorithm Compare,
it uses native DN after RAW Right Shift and replaces the selected Tone Mapping
for the final output. The Tone Mapping preview/PNG/interval CSV remain reference
outputs, marked as bypassed in the UI, overview and `pipeline.json`
(`tone_mapping.used_by_pipeline=false`). Execution records include native domain,
mode, gain, knee DN, high-DN fraction, active profile and clipping percentages.
A later Adaptive Tail step is rejected rather than silently discarding prior
filters. No extra files are written by preview.

RAW16 UVC also supplies native DN when this is the first enabled step. An 8-bit
UVC stream is processed as 8-bit; previously clipped detail cannot be restored.
Shared Image/UVC stage controls, JSON save/load/clone and Reset use the same
parameter schema. Old saved stages without the mode load as Classic.

The adaptive profile derives its knee from median + 4*max(IQR/1.349,1), requiring
at least 0.3% pixels above the knee and at least 30 DN to P99.95. It gives the
lower distribution gray levels up to 70 and maps the high-DN tail with a clipped,
smoothed histogram CDF mixed with 15% linear allocation, up to gray 240.
Maximum tail LUT slope is 3 Gray/DN. With no significant tail it falls back to
bounded linear mapping, with minimum full span 90 DN. This is intensity-based;
it neither detects hands nor suppresses noise.

The Background stage uses the selected percentiles/span/gain on the tail-mapped
8-bit values. Positive brightness offsets fade from full at gray <=70 to zero
at >=240; negative offsets fade to zero at black. A monotone envelope is applied
for extreme user-selected parameters. Large Scale uses the existing Q8 guide,
adding its deviation from the low-resolution guide median. It can strengthen
background differences and clip pixels; 0 is the tested recommendation.

On the three 20261106 RAW files, all nine combinations (Large Scale 0/0.25/0.5)
match the offline v2 candidate PNGs pixel-for-pixel; RAW16 UVC helper output also
matches. This is host/static verification, not SDK, physical UVC or board proof.
There is no adaptive temporal smoothing/hysteresis yet; continuous scene changes
and mode switching require separate evaluation before firmware deployment.
