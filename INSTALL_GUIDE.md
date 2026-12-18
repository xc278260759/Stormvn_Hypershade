# StormShade (Maya)
**Installation & Quick-Start Guide / Hướng dẫn cài đặt & sử dụng nhanh**

- **Author / Tác giả:** Stormvn *(with AI assistance)*
- **Compatibility / Tương thích:** Autodesk Maya 2022 – 2026 (PySide6 / PySide2), không cần cài thêm thư viện ngoài / zero external dependencies.
- **Renderers / Renderer hỗ trợ:** Ưu tiên mặc định **Redshift** (`RedshiftStandardMaterial`, `RedshiftOpenPBRMaterial`, `RedshiftBumpMap`, v.v.), đồng thời hỗ trợ đầy đủ **Arnold** (`aiStandardSurface`), **V-Ray** (`VRayMtl`), **Maya OpenPBR Surface**, **StandardSurface**, **Lambert / Blinn / Phong**.

---

## 🇻🇳 PHẦN 1: HƯỚNG DẪN TIẾNG VIỆT

### 1. Yêu cầu hệ thống
- Autodesk Maya 2022 trở lên (khuyến nghị Maya 2024–2026).
- Không cần cài `pip` hay thư viện Python bên ngoài.

### 2. Cách cài đặt (Chọn 1 trong 3 cách)

#### Cách 1: Kéo-thả trực tiếp vào Maya *(Khuyên dùng — Nhanh nhất)*
1. Giải nén file `.zip` vào một thư mục cố định trên máy (ví dụ: `D:\Tools\Stormvn_Hypershade`).
2. Mở Autodesk Maya và chọn **tab Shelf** bạn muốn đặt nút mở tool (ví dụ: `Custom` hoặc tự tạo tab `Stormvn`).
3. Kéo-thả file **`install_to_maya.py`** từ Windows Explorer thẳng vào **Viewport của Maya**.
4. Maya sẽ tự động tạo nút **`SHADE`** trên Shelf, lưu lại cấu hình Shelf và mở cửa sổ **StormShade** ngay lập tức.

> **Lưu ý:** Sau khi cài bằng Cách 1, **không xóa hoặc di chuyển** thư mục `Stormvn_Hypershade` sang chỗ khác. Nếu có di chuyển thư mục, chỉ cần kéo-thả lại `install_to_maya.py` từ vị trí mới để cập nhật nút trên Shelf.

#### Cách 2: Copy vào thư mục `scripts` của Maya
1. Giải nén và copy thư mục **`novashade`** vào:
   - `Documents\maya\scripts\novashade` *(hoặc `Documents\maya\<phiên_bản>\scripts\novashade`)*
2. Mở Maya → **Script Editor** (tab **Python**) và chạy:
   ```python
   import novashade
   novashade.launch()
   ```
3. *(Tùy chọn)* Bôi đen 2 dòng trên và kéo-thả lên Shelf để tạo nút bấm.

#### Cách 3: Chạy từ bất kỳ thư mục nào qua Script Editor
Mở **Script Editor** (tab **Python**) và chạy (thay đúng đường dẫn nơi bạn giải nén):
```python
import sys
p = r"D:\Tools\Stormvn_Hypershade"
if p not in sys.path:
    sys.path.insert(0, p)

import novashade
novashade.launch()
```

### 3. Hướng dẫn nhanh & Phím tắt
- **Nối dây kiểu Click dính chuột & Tự hút (Magnetic Snap):**
  - **Click chuột trái** vào bất kỳ cổng `Input` hoặc `Output` nào → dây nối dính theo con trỏ chuột (không cần giữ chuột).
  - Di chuyển gần cổng đích có kiểu dữ liệu tương thích → dây tự hút vào và phát sáng. Click chuột trái để nối (nếu nối từ màu sang scalar sẽ tự hiện bảng chọn kênh `R/G/B/A`).
  - Click ra **khoảng trống** (hoặc nhấn `Esc` / `Chuột phải`) để hủy nối dây.
- **Cổng "Other" (thuộc tính ẩn):** 2 chấm tròn ở mép trái/phải phần tiêu đề node cho phép tìm và nối nhanh mọi thuộc tính ẩn trên node; bấm nút **`+`** trên góc phải header node để bật/tắt cố định cổng lên card.
- **Mở rộng kênh `[+]` / `[-]`:** Bấm biểu tượng **`+`** trước tên cổng màu/vector/UV (như `base_color`, `outColor`, `uvCoord`) để xổ ra từng kênh con `R/G/B` hoặc `U/V`.
- **Chuột giữa (MMB) kéo-thả vào Inspector:** Giữ **MMB** kéo bất kỳ node nào trong đồ thị (hoặc Material ở cột trái) thả thẳng vào dòng thuộc tính bên **Inspector** để nối ngay vào kênh đó (kéo qua mục đang thu gọn sẽ tự mở ra; thả vào thẻ tiêu đề trên cùng của Inspector để xem thông số node đó).
- **`Tab`:** Mở **Quick Search** (tìm kiếm mờ theo tên/viết tắt như `rsm`, `rsb`, `rscc`, lưu lịch sử dùng gần đây & Favorites).
- **`Ctrl + F`:** Tìm & nhảy nhanh tới bất kỳ node / Backdrop nào ngay trong đồ thị đang mở.
- **Browser 5 Tab (`Mats | Tex | Util | SG | Light`):** Duyệt nhanh Material, Texture, Utility (kể cả Redshift utilities), Shading Group và Đèn trong scene.
- **Chuột phải thuộc tính & `Presets ▾` trên Inspector:** Hỗ trợ `Set/Delete Key`, `Expression`, `Copy/Paste Value`, `Reset to Default`, `Lock/Unlock`, và lưu/trộn preset vật liệu.
- **Backdrop nhóm màu:**
  - Quét chọn các node → **Chuột phải** chọn **`Create Backdrop Around Selected`** (hoặc bấm `Shift+B`) để bao bọc gọn đúng nhóm node đang chọn.
  - Bấm ô màu ở góc phải thanh tiêu đề Backdrop (hoặc chuột phải → **`Change Color`**) để đổi màu riêng cho từng Backdrop; double-click tiêu đề để đổi tên.
  - Backdrop tự lưu theo từng Material trong scene Maya (`fileInfo`).
- **`L` / nút `Layout`:** Sắp xếp đồ thị thông minh giữ nguyên từng khối Backdrop gọn gàng, không chồng đè.
- **`Ctrl + Chuột phải kéo`:** Dao cắt dây (Knife Cut).
- **`S`:** Solo / Xem trước node đang chọn trên object trong scene (nhấn `S` lần nữa để tắt).
- **`A` / `F`:** Frame All / Frame Selected.
- **`MMB kéo` / `Alt + LMB`:** Pan đồ thị; **Con lăn chuột / `Alt + RMB`:** Zoom.
- **`Ctrl + C / Ctrl + V / Ctrl + D`:** Copy / Paste / Duplicate node.
- **`Ctrl + T / Ctrl + W`:** Mở Tab đồ thị mới / Đóng Tab hiện tại.
- **Kéo-thả ảnh** từ Explorer vào đồ thị: Tự tạo `file` + `place2dTexture` và gán đúng `Raw` / `sRGB`.

### 4. Cập nhật & Khắc phục sự cố
- **Cập nhật phiên bản mới:** Ghi đè thư mục mới vào đúng vị trí cũ, rồi trong Maya vào menu **`Options → Reload StormShade`** (hoặc khởi động lại Maya).
- **Nơi lưu lịch sử Tab Search & Favorites:** `Documents\maya\<phiên_bản>\prefs\novashade_history.json`.

---

## 🇺🇸 PART 2: ENGLISH GUIDE

### 1. Requirements
- Autodesk Maya 2022 or newer (recommended: Maya 2024–2026).
- Works out of the box with Maya's built-in Python & PySide6/PySide2 — **no external packages required**.

### 2. Installation (Choose 1 of 3 methods)

#### Method 1: Drag & Drop into Maya Viewport *(Recommended)*
1. Extract the `.zip` archive to a permanent folder (e.g., `D:\Tools\Stormvn_Hypershade`).
2. Open Autodesk Maya and switch to the **Shelf tab** where you want the launch button.
3. Drag and drop **`install_to_maya.py`** directly into the **Maya Viewport**.
4. Maya will automatically create the **`SHADE`** shelf button, save your shelves, and open **StormShade**.

> **Note:** After using Method 1, do not move or delete the `Stormvn_Hypershade` folder. If you ever move it, simply drag and drop `install_to_maya.py` into the viewport again from the new path to update the shelf button.

#### Method 2: Copy to Maya `scripts` Folder
1. Extract the archive and copy the **`novashade`** subfolder into:
   - `Documents\maya\scripts\novashade` *(or `Documents\maya\<version>\scripts\novashade`)*
2. In Maya's **Script Editor** (**Python** tab), run:
   ```python
   import novashade
   novashade.launch()
   ```
3. *(Optional)* Select those two lines and middle-mouse drag them onto your Shelf to create a button.

#### Method 3: Launch from Any Custom Folder
Run this snippet in Maya's **Script Editor** (**Python** tab), replacing the path with your extracted location:
```python
import sys
p = r"D:\Tools\Stormvn_Hypershade"
if p not in sys.path:
    sys.path.insert(0, p)

import novashade
novashade.launch()
```

### 3. Quick Guide & Shortcuts
- **Sticky Click-to-Connect & Magnetic Snapping:**
  - **Left-click** any `Input` or `Output` socket to attach a live wire to your cursor (no need to hold the mouse button).
  - Move near any compatible target port to magnetically snap and highlight; left-click to connect (color-to-scalar connections open a channel picker `R/G/B/A`).
  - Left-click **empty space** (or press `Esc` / `Right-Click`) to cancel wiring.
- **"Other" Header Dots (Hidden Attributes):** Click or snap onto the circular dots on the left/right edges of a node header to search and connect any hidden Maya attribute. Use the **`+`** button in the header to pin/unpin ports on the card.
- **Expandable `[+]` / `[-]` Compound Channels:** Click **`+`** next to color, vector, or UV ports (e.g. `base_color`, `outColor`, `uvCoord`) to expose `R/G/B` or `U/V` sub-channels.
- **MMB Drag & Drop to Inspector:** Middle-mouse drag any graph node (or material from the left sidebar) directly onto an Inspector attribute row to connect it (hovering over collapsed sections auto-expands them; dropping on the Inspector top header inspects that node).
- **`Tab`:** Open **Quick Search** (fuzzy/acronym matching like `rsm`, `rsb`, `rscc`, plus Recent History & Favorites).
- **`Ctrl + F`:** Find and jump directly to any node or Backdrop in the current graph.
- **5-Tab Scene Browser (`Mats | Tex | Util | SG | Light`):** Browse scene Materials, Textures, Utilities (including Redshift utilities), Shading Groups, and Lights.
- **Inspector Right-Click & `Presets ▾`:** Keyframe (`Set/Delete Key`), `Expression`, `Copy/Paste Value`, `Reset to Default`, `Lock/Unlock`, and node Preset Replace/Blend/Save.
- **Color-Coded Backdrops:**
  - Marquee-select nodes → **Right-Click → `Create Backdrop Around Selected`** (or press `Shift+B`) to wrap them tightly.
  - Click the color swatch on the Backdrop's top-right header (or **Right-Click → `Change Color`**) to customize each Backdrop's color; double-click the title to rename.
  - Backdrops persist per material inside Maya scene `fileInfo`.
- **`L` / `Layout` button:** Backdrop-aware DAG Auto Layout that keeps each group intact with zero overlap.
- **`Ctrl + Right-Drag`:** Knife-cut wires.
- **`S`:** Solo / preview the selected node on scene geometry (press `S` again to clear).
- **`A` / `F`:** Frame All / Frame Selected.
- **`MMB Drag` / `Alt + LMB`:** Pan; **Mouse Wheel / `Alt + RMB`:** Zoom.
- **`Ctrl + C / Ctrl + V / Ctrl + D`:** Copy / Paste / Duplicate nodes.
- **`Ctrl + T / Ctrl + W`:** New graph tab / Close current tab.
- **Drag & Drop Image Files** from Explorer into the canvas: Auto-creates `file` + `place2dTexture` with automatic `Raw` / `sRGB` color space detection.

### 4. Updating & Troubleshooting
- **Updating:** Replace the files in your folder with the new version, then click **`Options → Reload StormShade`** in Maya (or restart Maya).
- **History & Favorites storage:** `Documents\maya\<version>\prefs\novashade_history.json`.
