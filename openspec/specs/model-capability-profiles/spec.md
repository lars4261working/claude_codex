# model-capability-profiles Specification

## Purpose
TBD - created by archiving change add-model-capability-profiles. Update Purpose after archive.
## Requirements
### Requirement: M1 Capability, runtime and resource facts remain separate

系統 SHALL 分離 ModelCapability、RuntimeCapability、ResourceProfile 與 immutable ResolvedModelProfile，記錄模型/variant、modalities、tools、effort 映射、context/output 單位、tokenizer/template、runtime identity、來源與 verified/declared/unknown。模型理論上限 MUST NOT 覆蓋現有本機記憶體安全限制；未知值不得填成已驗證能力。

#### Scenario: A model advertises a large context

- **WHEN** 理論模型 context 大於目前 Mac 的已知安全 request budget
- **THEN** effective 限制保留更小的本機安全 cap，UI 能說明來源與單位。

#### Scenario: Runtime or weights change

- **WHEN** 同模型名稱的 runtime、template 或 weights fingerprint 改變
- **THEN** 舊的 verified 狀態失效或重新查核，不因名稱相同而沿用驗證結論。

#### Scenario: Custom metadata declares extra functionality

- **WHEN** 自訂資料宣稱 runtime 未支援的圖片或工具能力
- **THEN** resolver 不擴張 runtime 功能，資料不作為 argv 程式或 import 指令執行。

### Requirement: M2 One resolved profile controls each actual turn

系統 SHALL 在 route 選定後、實際請求前解析一次 profile，讓 engine、router、compact、tokens、backend 與 UI 使用同一回合 snapshot。backend SHALL 以此組出實際 CLI argv/HTTP fields，token counter SHALL 使用相符 tokenizer/template identity；設定變更 MUST 只影響下一回合。

#### Scenario: A variant crosses all dispatch layers

- **WHEN** 使用者從真入口選擇 variant 並發出請求
- **THEN** 實際 HTTP/CLI 的 model identity、runtime 和 token counter 與 resolved profile 一致，不能只在設定畫面顯示正確。

#### Scenario: User switches model during a running turn

- **WHEN** 回合開始後使用者變更模型設定
- **THEN** 目前回合保持已凍結 profile，UI 顯示 active revision；下一回合才採用新設定。

#### Scenario: A native session is resumed

- **WHEN** Claude 或 Codex 使用既有原生 session 啟動
- **THEN** 保留原 session/reference 和登入流程；profile 不重建新 session 或宣稱控制 CLI 未暴露的能力。

### Requirement: M3 Effort labels and wire values have exact semantics

系統 SHALL 分開 effort 的 UI label、config value、wire value 與 omit/off/unknown 語意，依所選模型和 runtime 提供選項。Qwen thinking 關閉時 MUST 不送 reasoning_effort，並保留既有 final/summary/classifier 的 no-thinking 行為。已知不支援的 effort SHALL 顯示原因並採明定 legacy default，不得假稱已送出該值。

#### Scenario: Qwen thinking is disabled

- **WHEN** 設定存有 effort 偏好但此請求 thinking 關閉
- **THEN** HTTP request 不含 reasoning_effort，UI 顯示偏好目前未生效，其他必要 no-thinking 請求仍維持既有行為。

#### Scenario: Native default is selected

- **WHEN** 使用者選擇 default/omit
- **THEN** backend 不新增 effort override；不將 omit 翻成 off 或任意數值。

#### Scenario: Stored effort is unsupported by a known model

- **WHEN** 既有設定值不在已查核的 model/runtime 能力中
- **THEN** 選單排除該值並回報相容處置，記錄實際採用的 legacy default/wire 行為。

#### Scenario: An unknown native model receives an explicit effort

- **WHEN** 使用者對未知能力模型明確選擇原後端允許的 effort 值
- **THEN** 以 unverified passthrough 明示而非 verified；CLI 拒絕時回報錯誤，不偷偷切模型或換另一個 effort。

### Requirement: M4 Variant changes reset the complete managed budget set

系統 SHALL 以完整 VARIANT_LIMIT_KEYS 聯集解析每次版本切換，未宣告值回 baseline DEFAULTS，不能殘留前個 variant 的限制。有效 cap SHALL 僅在相同單位間取限制；既有 Flash-Next tools/worker 關閉條件與 REAP 安全上限 MUST 維持，除非另有明確規格及實測變更。

#### Scenario: Variants are switched consecutively

- **WHEN** 設定依序從 flash_next 切至 flash_next_reap 再回 original
- **THEN** 全部 managed keys 與各版本獨立解析結果相同，最後不保留中間版本的 budget 或 tool disable 設定。

#### Scenario: Character estimates and token caps coexist

- **WHEN** 某路徑只能提供字元 fallback，另一限制以 tokens 表示
- **THEN** 保留各自單位及估算精度，不用固定除數把字元數宣稱成精確 token count。

#### Scenario: Model capability conflicts with a resource restriction

- **WHEN** 模型宣告支援 tools，但目前 variant 的既有資源策略禁止 tools/worker
- **THEN** effective profile 仍禁止對應功能並標示資源原因。

### Requirement: M5 Interfaces consume the same capability catalog

系統 SHALL 讓 TUI、Web、CLI 與 controller 消費同一 serializable capability catalog，保留既有 setting keys、native flags、variant 和 native model override 的不同語意。已知不支援的圖片輸入 SHALL 在昂貴模型載入前回報；未知資訊不得被 UI 當成確認支援。

#### Scenario: Web and TUI display effort for the same model

- **WHEN** 兩個介面取得相同 profile revision
- **THEN** 顯示相同可選值、預設與不支援原因，不依各自硬編碼 enum 產生矛盾選單。

#### Scenario: Image is sent to a known text-only runtime

- **WHEN** 使用者提交圖片而 effective profile 明確不支援
- **THEN** 載入大型權重或發送無效請求前回報可理解的原因，保留使用者輸入。

#### Scenario: An unfamiliar model uses native default

- **WHEN** 使用者選擇尚無完整 metadata 的原生模型
- **THEN** 仍可走既有 native-default 路徑，能力標 unknown，不強制改用另一模型。

### Requirement: M6 Observation and rollback preserve existing dispatch

系統 SHALL 提供初始 legacy 及 observe/enforce 遷移模式。Observe SHALL 比較新 profile 與 legacy 實際派送且只發出一次請求；啟用 enforce 前差異必須有驗收或明確規格。新 metadata SHALL 可獨立停用，不能覆寫原生設定、模型權重或對話持久化格式。

#### Scenario: Observer detects a mapping difference

- **WHEN** 新 profile 計算與真正 legacy wire fields 不同
- **THEN** 只發送 legacy 請求一次，記錄去除敏感內容的差異欄位與 digest，不能發第二次請求探測。

#### Scenario: Capability layer is disabled or unreadable by old code

- **WHEN** 回退至 legacy 或基準程式遇到較新版 capability metadata
- **THEN** 保留原 keys、原生 session 和既有 tables/resolver 路徑，不以新 derived profile 改寫歷史資料。

#### Scenario: Rollback follows a changed effort selection

- **WHEN** 使用者切回舊程式與既有設定 fixture
- **THEN** 實際派送符合該版本已保存的設定語意，不靠重寫 native CLI config 才能啟動。

