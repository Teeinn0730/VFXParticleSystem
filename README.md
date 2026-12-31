# VFX Particle System

<img src="docs/liquid.gif" width="800" alt="粒子包成液體，撞上球後流到地面">

仿 Unity Particle System 的 Blender 粒子外掛。同一組粒子可以做成液體，也可以驅動 MantaFlow 煙火並輸出 Flipbook。

| Explosion | Fire | Smoke |
|---|---|---|
| <img src="docs/explosion.gif" width="256" alt="爆炸 Flipbook"> | <img src="docs/fire.gif" width="256" alt="火焰 Flipbook"> | <img src="docs/smoke.gif" width="256" alt="煙霧 Flipbook"> |

由 Advanced VAT 0.11.1 的粒子系統和 Manta Flipbook 0.5.0 合併而成，不需要另外安裝它們。

## 安裝

需要 Blender 5.2 以上（在 5.2.6 LTS 測試）。Blender 4.2 到 4.5 請用 [1.0.1](../../releases/tag/v1.0.1)，原始碼在 [`blender-4.3`](../../tree/blender-4.3) 分支。

1. 如果裝過 Advanced VAT 0.11.1 或更早的版本，**先更新到 0.12.0**，舊版在 Blender 5.2 打開舊檔時會弄壞裡面的粒子。Manta Flipbook 已經併進來，可以停用。
2. `Edit > Preferences > Get Extensions > 右上角 ∨ > Install from Disk`，選從 [Releases](../../releases/latest) 下載的 `VFXParticleSystem-Blender-2.6.0.zip`。

面板在 3D 視窗側欄（N）的 **VFX Particles**。

## 開始使用

1. **Add Particle System**：Fountain、Burst、Drift 是一般粒子；Explosion、Fire、Smoke 會連同流體範圍、相機和燈光一起建立。
2. 在 **Render** 的 **Render As** 選擇要做成什麼，切換時兩邊的設定都會保留。

| Render As | 結果 |
|---|---|
| Points | 快速預覽 |
| Mesh | 每顆粒子放一個物件 |
| Liquid Surface | 包成一整片液體網格。裝了 Advanced VAT 時會出現 **Set Up Fluid VAT** |
| MantaFlow | 粒子驅動煙霧和火焰。粒子本身不會被算圖 |

**Main** 最上面的 **Timeline Start** 和 **End** 是整條時間軸的範圍（格），和 Blender 時間軸上的是同一組數字，下方會換算成秒。使用 Preview Range 時改成顯示那個範圍。**Duration** 則是粒子一輪發射的秒數。

已經有的粒子要改做煙火：Render As 選 **MantaFlow**，再按下方的 **Set Up Fluid**。每個場景只有一組煙火，重新設定會取代原本的那組。

## 等待與進度

需要等待時，按過的按鈕會變成跑條。

| 什麼時候 | 可以繼續工作 | 取消 |
|---|---|---|
| 改了參數後重新模擬。浮動播放面板的標題列也有跑條 | 可以 | 不需要 |
| Open Preview 讀取算好的圖 | 可以 | Esc |
| Simulate、Render、Export | 可以 | ✕ |

例外是液體：**Compute Anyway** 後，單一格的網格是由 Blender 一次算完，中途無法回報進度。按之前請看 Liquid Cost 顯示的每格秒數。

## 參數模式

<img src="docs/modes.gif" width="800" alt="Speed 的四種模式">

數值右邊的小箭頭可以切換模式，和 Unity 一樣：

| 模式 | 作用 |
|---|---|
| Constant | 固定值 |
| Curve | 曲線 × Multiplier |
| Random Between Two Constants | 在 Min 和 Max 之間隨機 |
| Random Between Two Curves | 在兩條曲線之間隨機 |

曲線的 X 軸：

| 對應 | 參數 |
|---|---|
| 0 到 Duration，Looping 時每輪重來 | Lifetime、Speed、Size、Gravity、Inherit Velocity、Rate、Burst Count、Arc Speed、Noise Scroll |
| 粒子從出生到死亡 | Drag、Force、Velocity over Lifetime 全部、Size over Lifetime、Noise Strength、Bounce、Friction |
| 整條時間軸，從 Timeline Start 到 End | Dissolve Strength |

隨機值通常每顆粒子不同。例外是影響整個系統的參數：Rate、Arc Speed、Noise Scroll 每輪 Duration 換一次，Burst Count 每次爆發換一次。

## Velocity over Lifetime

<img src="docs/velocity.gif" width="800" alt="Linear、Orbital、Radial 的組合">

| 參數 | 作用 |
|---|---|
| Linear | 沿 X、Y、Z 移動，單位 m/s |
| Space | 上面和 Orbital 的方向依發射器（Local）或世界（World） |
| Orbital | 繞 X、Y、Z 軸旋轉，單位是弧度／秒。粒子自己的速度也會跟著轉，所以向外噴的粒子會形成螺旋 |
| Offset | 旋轉中心和發射器的距離 |
| Radial | 遠離中心的速度，負值是靠近 |
| Speed Modifier | 所有移動的倍率。舊版的 Speed over Lifetime 曲線在這裡 |

## Shape 的 Emit From

<img src="docs/shapes.gif" width="800" alt="從圓錐體積、方塊邊線、方塊表面、模型內部發射">

| Shape | 選項 |
|---|---|
| Cone | Base（底面）、Volume（整個圓錐，長度是 Length） |
| Box | Volume、Shell（六個面）、Edge（十二條邊） |
| Mesh | Surface、Volume（模型內部，模型必須封閉） |
| Sphere、Hemisphere | 用 Radius Thickness：1 是整顆，0 是表面 |

## 液體

<img src="docs/flow.gif" width="800" alt="Volume Smooth 關閉、開啟、再加上 Speed Stretch">

| 參數 | 作用 |
|---|---|
| Volume Smooth | 在變成網格之前先平滑，水滴會融成水膜和水絲，不再是一顆顆的球。0 是關閉，也就是 2.0 以前的樣子；數值越大越平滑也越慢 |
| Speed Stretch | 快速移動的水滴往後拉出尾巴，長度是速度 × 這個數值（秒） |
| Surface Radius、Voxel Size | 水滴的粗細和網格的精細度。半徑小於 1 個 Voxel 的水滴可能消失 |
| Smooth Iterations | 變成網格之後再平滑，太大會讓細處變瘦 |
| Min Thickness | 比這個數值（公尺）更小或更細的水滴會直接消失，0 是關閉。從 0.01 開始慢慢調高；Smooth Iterations 越大水滴越細，需要的數值越小 |
| Threshold | 只在 Volume Smooth 為 0 時使用 |

**Liquid Cost** 會預估負擔。太重時改顯示點，避免 Blender 卡住；確定要算再按 **Compute Anyway**。Voxel Size 加倍，時間大約減半。

## Dissolve

讓液體破成水滴後消失。**Strength** 是 1 時完整，-1 時全部消失，並支援四種模式：

| 想要的效果 | 做法 |
|---|---|
| 整片液體隨時間軸溶解 | Curve，預設曲線就是從 1 到 -1。改 Start 或 End 時會跟著伸縮 |
| 每顆粒子在自己的壽命中慢慢溶解 | By Age 調高 |
| 每顆粒子溶解的程度不同 | Random Between Two Constants |
| 每顆粒子溶解的快慢不同 | Random Between Two Curves |

曲線固定對應場景的 Start 和 End，不受 Preview Range 影響，所以預覽和算圖的結果相同。

## 煙火與 Flipbook

先存檔，輸出預設在 .blend 旁的 `flipbook` 資料夾。

1. **Fluid**：調整煙火，按 **Simulate Preview** 試跑。
2. **Render**：設定格數、大小和相機。
3. **Simulate and Render**：在背景模擬並算圖，期間可以繼續工作。
4. **Color Grading > Open Preview**：調色，不需要重新模擬。
5. **Flipbook > Export Flipbook**：輸出。

| 改了什麼 | 需要重做 |
|---|---|
| 粒子、煙火設定、範圍、First Frame、Step、總格數 | 模擬與算圖 |
| 相機、燈光、Smoke Density、Samples、每格像素 | 只要 Render Cells |
| 調色、淡入淡出 | 只要 Export |

輸出檔：

| 檔案 | 內容 |
|---|---|
| `名稱_8x8.png` | 成品，sRGB |
| `名稱_8x8_data.png` | 給 shader 換色用。R 主光、G 火、B 環境光、A 不透明度。匯入時關閉 sRGB；RGB 存的是平方根，使用前先平方 |
| `名稱_8x8_motion.png` | Unreal 的 FlipBook_MotionVectors 用。匯入時關閉 sRGB、壓縮選 VectorDisplacementmap，Intensity 填面板上的 **Motion Intensity** |
| `名稱_flipbook.json` | 行列數、FPS、尺寸與調色參數 |

`名稱_work` 是模擬快取，不再調整後可以刪除。

## 舊檔案

1.0 在 Blender 4.x 存的檔案可以直接打開。用 5.2 存檔後，不一定能完整回到 4.x，請先備份。液體網格是由 Blender 產生，和 4.x 會有些微差異，粒子位置不變。舊檔的 Volume Smooth 會是 0，液體外觀不會自己改變。例外是用過 Curvature Smooth 的液體：這個功能在 2.6 移除了，請改用 Volume Smooth 和 Min Thickness。

Advanced VAT 0.2 到 0.11 和 Manta Flipbook 0.1 到 0.5 的檔案，打開時會自動轉換，參數、關鍵影格、驅動器和曲線都會保留。**存檔後就無法再用舊外掛編輯粒子，請先備份。** 手動改過節點的粒子不會轉換。

## 限制

- 每個場景一組煙火，同時最多 4000 顆粒子驅動它。
- MantaFlow 只支援煙霧和火焰，液體使用 Liquid Surface。
- 直接改煙火設定時，MantaFlow 會刪除現有的模擬快取，這是 Blender 本身的行為。

## 開發

```
blender -b --factory-startup -P tools/package.py
blender -b --factory-startup -P tests/test_particles.py -- <輸出資料夾> [測試名稱...]
blender -b --factory-startup -P tests/test_fluid.py -- <輸出資料夾> [測試名稱...]
```

`package.py` 會在 `dist` 產生安裝用的 zip。改了 `emitter.py`、`surface.py` 或 `look.py` 後要重新執行 `package.py`。它會更新預先建好的節點 `tree.blend`；沒有更新時外掛仍可使用，但第一次新增粒子時要先準備節點。

授權：GPL-3.0-or-later。
