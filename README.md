# Mesh Reference Sculpt v0.28.0

Blender 4.2+ アドオン。CTとZEISSの位置合わせ済みメッシュから補完用領域を抽出します。Blender標準のスカルプトマスクを使用します。

## 現在の使い方 — 面の抽出ウィザード（7段階）
Preferences > Add-ons > Install from Disk でZIPを指定し有効化。3DビューのNキー > Reference Sculpt > 「面を抽出」。通常は固定サイドバーに作業フローを表示します。処理やモード切替で一時的な小窓が閉じても、工程はサイドバーで保持されます。「小窓を開く（任意）」で従来の補助小窓も使えます。各処理を実行し、結果を確認して「次へ」を押します。
1. メッシュの指定：ZEISSとCTを指定し、CTをアクティブにする。Dyntopo OFF、Global Undo ON。参照メッシュを全選択。
2. マスクの投影。
3. マスク反転。
4. 境界基準でマスクを限定（完了後に次へ）。閉じた境界は自動取得するので事前の表示操作は不要。
5. マスクの微調整（拡大・縮小・標準マスクブラシ）。
6. 抽出範囲の確認（輪郭幅・表示確認）。
7. 面を抽出。別オブジェクトを生成し、ゴミ取り側の作業対象に自動登録します。

既存表面上のマスク除外は抽出工程から撤去しました。「戻る」「次へ」は表示移動のみで、操作のUndoや自動実行はしません。

## ゴミ取り（既存表面上）— 独立ウィザード（5段階）
面を抽出した後、サイドバーの「ゴミ取り（既存表面上）」を押す。別のメッシュを手動指定して単独使用することも可能です。
1. 基準ZEISSと抽出済みCTを確認し、「抽出メッシュを作業対象にする」でSculpt Modeへ。
2. 境界保護幅を設定して「既存表面上のゴミを判定」。抽出済みCTの全頂点からZEISSの最近傍三角面を検索し、残す範囲のマスクを新規生成。距離上限なし、開いた境界を保護。逆向き法線の保護は「反対向きの面を保護（法線）」でON/OFF可能（初期値ON）。OFFでは内壁の誤除去に注意し、再判定後に確認してください。
3. 残すマスクを拡大・縮小、または標準ブラシで調整。黒いマスクは残す範囲。
4. 残す面／消す面を切り替えて確認。
5. 「ゴミ取り結果を出力」で_Cleanオブジェクトを生成。全頂点が非マスクの面だけを除去し、境界の混在面は残します。抽出時の輪郭帯は追加しません。元の抽出メッシュと元CT/ZEISSの形状を保持。

抽出とゴミ取りは別々の参照・対象を保持します。ゴミ判定の再実行は対象のマスクを初期化します。最近傍面判定は近似のため、穴付近・薄い壁・法線不整合では過剰除去や除去漏れがあり得ます。境界保護幅はワールド座標単位（初期値0.15）。抽出・ゴミ取りとも小窓の実機動作、モード切替、Undoは未検証です。

## 穴の境界 — 共通ツール（v0.24.0）
Nキー > Reference Sculpt > 「穴の境界」。面抽出から独立して利用可能。
- 基準メッシュを指定し、Object Modeで「境界を取得・表示」。すべての閉じた境界をオレンジの線でプレビューする。「非表示」はプレビューだけを解除する。
- 「面抽出の基準に使う」で共通の基準メッシュを抽出側に設定可能。抽出側は従来通り全ての閉じた境界を自動検出する。個別穴の登録は抽出範囲を制限しない。
- 個別の穴を使う場合、基準メッシュのEdit Modeで閉じた境界辺を一つ選び「選択した穴の境界を登録」。Object Modeに戻って利用する。
- 「境界線カーブ」を展開し、全穴または登録した穴を指定して「線カーブを生成・更新」。実測頂点に沿った閉じたPOLYカーブを別オブジェクトとして作成する。滑らかさによる形状変更はしない。線の半径、オブジェクト色、表示・非表示・削除が可能（Solidの色表示はビューポート設定に依存）。生成し直すとこの機能で直前に作ったカーブを置き換える。元の基準メッシュは変更しない。
- 「推定表面ガイド」を展開して以下の手順へ。境界線、カーブ、推定面の表示は互いに独立。

境界表示とカーブは生成時の座標を保持するため、基準を移動・編集した場合は再取得・再生成する。基準の変更時は個別穴の登録を解除する。カーブや推定面は自動で削除されない。Blender実機未検証。

## 推定表面ガイド — CTの手動修正補助
Nキー > Reference Sculpt > 「穴の境界」 > 「推定表面ガイド」。自動修復・吸着・専用ブラシ・信頼度色分けは行いません。
1. ZEISSを単独選択し、Tabで編集モード、辺選択にして閉じた穴の境界辺を1つ選択。共通の穴の境界メニューで「選択した穴の境界を登録」を押す。
2. Object Modeに戻り、周辺の参照範囲（初期5段）と推定面の細かさ（初期32）を設定。「推定面を生成・更新」。境界の位置は固定し、周囲の実測点をロバスト二次曲面（条件不良時は平面）で近似。境界の高さの差を内部へ滑らかに補正し、局所投影領域を三角面で埋める。
3. 色・不透明度（初期35%）・表示・CT越し表示・ワイヤーを調整。推定面は選択不可・レンダー対象外の別オブジェクトで、GPUオーバーレイとしてSolid/Sculptでも半透明表示。再生成は前のガイドを置き換える。削除ボタンでガイドだけ削除。
4. 「推定面マスク・手動修正」を展開し、作業CTを指定して「CTをスカルプト対象にする」。直前の抽出済みCT／ゴミ取り結果は自動登録される。別のCTも指定できる。
5. 必要なら推定面基準のマスクを生成。「近傍」は許容距離内、「外側」「内側」は許容距離より外の各側を保護する。距離はワールド座標単位で局所投影軸方向に測定（最短距離ではない）。最大探索距離（初期2）は片側の上限で、裏面や離れた別面の巻き込みを減らす。内外は反転可能。
6. 推定面の投影範囲・探索距離外の既存マスクはそのまま。範囲内は新しい判定で更新するか「既存マスクに追加」を選択。拡大・縮小・反転・全解除とBlender標準スカルプトブラシを使用。変形後は必要に応じてマスクを再生成。

注意：推定面は実測面ではない。大穴、彫刻、強い曲率、局所平面への投影が重なる穴は正確に推定できない場合がある。投影が交差する境界等はエラーとする。1つの閉じた穴を対象にし、ガイドは同時に1枚。境界は最大30000頂点。元のZEISS/CTの頂点は生成・マスク処理では移動しない。Dyntopo OFF、Global Undo ON、モディファイア・シェイプキーなしの基準メッシュを使用。Blender実機未検証。

## 色分けの作業フロー（v0.28.0）
「色分け」内の4工程を直接切り替え可能。前後ボタンは処理を自動実行しない。
1. 登録：A/A'（ZEISS）またはB/B'（CT）の原本と作業中メッシュ。比較だけなら片方のペアでよい。各登録欄の横に色を指定する。
2. 比較：ZEISSまたはCTを選び、差分許容距離と法線角度許容差を設定。「差分を計算・更新」で作業メッシュの元形状に対する一致面・差分面を分類し、直接色表示する。
3. 確認・更新：作業メッシュをそのまま編集し、形状変更後に再計算。表示・非表示、判定を変えずに色だけ更新する操作が可能。手動更新方式であり、自動追従する差分判定ではない。
4. 統合出力：4メッシュと任意の最終統合メッシュを登録し、従来の色付き新規メッシュを生成する。

比較はObject Modeまたは対象をアクティブにしたSculpt Modeで実行する。Dyntopo OFF、Global Undo ON、作業メッシュは単独ユーザー。メッシュの形状や既存材質は変更せず、専用のFACE整数属性 mrs_compare_class とCORNER色属性 MRS_Comparison を追加する。Solid表示の色タイプをVERTEXに変更するため、表示色設定は同じ3Dビューの他オブジェクトにも影響し得る。「比較色を非表示」で元の色タイプに戻す。既存色属性は削除しない。比較色属性は非表示にしても保存される。比較判定は実行時のスナップショットであり、スカルプト・リメッシュ後には再計算する。元の原本や既存材質を変更しない。Blender実機未検証。

面の抽出、ゴミ取り、色分けの作業フローはサイドバー常設を基本とする。補助ポップオーバーは任意で開けるが、Blenderの仕様上閉じる可能性が残る。閉じても現在工程は維持される。

## 色分け — 修正差分・由来の記録（v0.27.0）
Nキー > Reference Sculpt > 「色分け」。位置合わせ済みの4つの別メッシュを登録し、それぞれの登録欄の右にある色選択で出力色を設定する。
- A：ZEISS原本（青）。A'と比較して原本形状に一致した面の色。
- B：CT原本（紫）。B'と比較して原本形状に一致した面の色。
- A'：ZEISS修正後（橙）。Aと一致しない追加・変形面の色。
- B'：CT修正後（桃）。Bと一致しない追加・変形面の色。
- 任意の最終統合メッシュ：指定するとその表面をコピーして分類する。A'・B'の両方と対応しない面や曖昧な面は別色（灰）とする。未指定の場合はA'とB'を一つのオブジェクトにまとめるが、頂点の溶接や重複除去は行わない。

差分許容距離（初期0.05）、法線角度許容差（初期30度）、最終面の対応距離（初期0.1）、曖昧判定距離（初期0.005）を調整して「色分け済み統合メッシュを生成」。距離はワールド座標単位。Object Mode、Global Undo ON、未適用モディファイア・シェイプキーなしの位置合わせ済みメッシュを使用する。Escで処理を中断できる。

各出力三角面の中心・内側3点・辺中点3点を比較先の最近傍三角面に照合し、距離と法線角度の条件を満たすか判定する。法線の表裏反転だけでは形状変更と判定しない。元メッシュは変更しない。これは幾何差分の推定であり、実際の編集履歴・測定精度の保証ではない。許容差以下の修正、同じ形状の人工面、微小な穴などは区別できない場合がある。色の境界精度は三角面の大きさにも依存する。削除された面の別出力は未実装。

生成された MRS Colored Mesh は面ごとの材質、CORNER色属性 MRS_Provenance、FACE整数属性 mrs_provenance（0=ZEISS実測由来、1=CT実測由来、2=ZEISS修正、3=CT修正、4=不明・接合）、入力名・判定設定・面数のカスタムプロパティを保持する。色の変更後は「色だけ更新」で再判定せずに更新できる。BLEND保存を推奨。OBJ+MTLでは材質色、PLYでは頂点色への変換による色の保存が可能（エクスポート設定依存、色境界が混ざる場合あり）。STLは標準形式では色情報を保持できない。ファイル出力はBlender標準のエクスポートを使用する。Blender実機・大規模CTでの速度やメモリ使用量は未検証。

## 面の表裏をそろえる（v0.26.0）
1. 作業メッシュの変更したい範囲をスカルプトマスクで指定。
2. 「面の表裏をそろえる」を展開し、対象範囲を選択する。初期値「マスクに接する面も」は1頂点でもマスク値0.5以上の面を含む。「マスク内のみ」は全頂点が該当する面のみ。
3. 「クリックした面の向きにそろえる」を押し、同じ作業メッシュ内の正しい向きの面をクリック。基準面はマスク外でも指定可能。Escで中止。
4. 基準面の実際のワールド空間の幾何法線と、対象面それぞれの法線の内積を比較し、逆向きの面だけ反転する。視点方向は基準にしない。基準面は反転しない。直交・退化した面は変更しない。
5. 表裏の色表示で確認。処理後は対象面数、反転面数、直交・退化で維持した面数を表示。

以前の視点方向・連続面方式は廃止。頂点座標や形状は変更しない。局所的な補完面向けであり、強く湾曲した面、折り返し、内外壁を含む広い範囲では本来の向きや共有辺の整合を保証しない。Dyntopo OFF、Global Undo ON。Blender実機未検証。

操作ボタン・設定値の日本語マウスオーバー説明は維持。

## 境界線接合（ZEISS × CT）
1. ZEISSと補完用CTメッシュを位置合わせし、重複部分を事前に整理する。
2. ZEISSを単独で選択し、Tabで編集モード、辺選択（2キー）にする。接合したい開いた境界辺を連続して1本選択する。メッシュブリッジの「ZEISS側の境界を登録」を押す。
3. Object Modeに戻り、CTを選択して同様に編集モードで対応する境界辺を選び、「CT側の境界を登録」。両方とも開いた線、または両方とも閉じた輪にする。頂点数の一致は不要。
4. Object Modeで「接合プレビュー・Enterで確定」。青と橙の境界、緑の三角面を確認する。閉じた輪は左右矢印キーで対応位置を1頂点ずつ調整できる。Escで中止。
5. 必要なら新規接合面の平滑化回数を変更し、プレビューし直す。0は直接三角面で接続、1以上は接合部を横断する辺の中点を追加して追加頂点だけを平滑化する。
6. Enterで新しい MRS Joined mesh を作成。元の両メッシュは削除せずビューポートで非表示にする。接合面は両側の元頂点を共有し、独立したパッチではない。元のワールド座標・面構成を維持し、追加面に mrs_bridge_patch（FACE/BOOLEAN）を付ける。

注意：選択は分岐のない連続した境界1本のみ。閉じた輪と開いた線の混在は不可。形状・トポロジーを変更した場合は境界を再登録。法線の向きが整合しない場合は修正してから再実行。接合対象以外の穴・非多様体・重複は修復しない。自己交差の完全検査は未実装。新規メッシュは形状用であり、元の材質、UV、マスク等の属性は転写しない。元メッシュは保持する。大規模データでは全頂点と面の複製にメモリを要する。Blender実機未検証。

以下は旧版を含む変更履歴です。削除済み機能の説明も歴史的記録として残しています。

## 変更履歴
0.1.0: 4ブラシの試作、平面/二次/RBF、法線4方式、平滑化4方式、延伸3方式、奥行き4方式、ワイヤープレビュー、設定JSON。Poisson/ARAPは仕様を保持し未実装と明示。

## v0.2.0 — Surface Reconstruction (experimental)
Select a local target mesh patch in Edit Mode, return to Object Mode, assign the reference mesh reference, and open Reference Sculpt > Surface Reconstruction. Set cell size in scene units, depth statistic (Median, Mean, Outer or Inner), and optional residual smoothing iterations. Click Build surface preview. A separate triangular mesh is created; inspect it and delete unwanted previews manually. Original meshes are unchanged. Existing brushes remain available.

Algorithm: fit a local quadratic reference height h(u,v) using up to 160 nearby reference vertices. For each selected target mesh vertex calculate residual r=z-h(u,v). Bin projected coordinates into square cells of width d; aggregate residuals by median, mean, maximum or minimum. Outer/Inner mean positive/negative reference-normal direction, not guaranteed physical exterior/interior. Optional smoothing uses r_new=0.5*r+0.5*mean(four neighboring residuals), with missing neighbors replaced by the current value. Reconstruct cell centers at z=h+r and triangulate occupied neighboring cells. No automatic hole filling or stitching to the original mesh. Settings are exported in JSON; preview objects retain reconstruction settings as custom properties.

Limitations: local single-valued height-field patches only; folds, opposing surfaces and sparse samples may produce incorrect or disconnected results. Vertex density biases statistics. Cell size controls detail and boundary approximation. No watertightness or measurement accuracy guarantee. Blender runtime and real target mesh validation pending. Poisson and ARAP remain reserved. No automatic replacement of the source patch.


## v0.3.0 — Upper envelope and enclosed holes
Outer is now the default. Reverse upper direction flips the fitted reference normal if it points toward the wrong side. Each occupied grid cell retains the maximum target mesh residual in Outer mode. This is a vertex-sampled upper envelope, not a ray-traced surface: exposed lower layers can still be picked through upper-layer holes. Max enclosed hole cells (default 100, zero disables) fills only bounded empty grid components up to the specified cell count. Four-neighbor flood fill identifies exterior-connected gaps and leaves them unchanged. Interior residuals are initialized to the mean boundary residual and iteratively updated by the four-neighbor mean (discrete harmonic interpolation, Jacobi, up to 200 iterations or change below cell size times 1e-5). The quadratic reference height is then added back. Interpolated areas are estimates, not measured target mesh data. Source objects remain unchanged; no automatic stitching. Grid cap: one million cells for hole detection. Runtime validation pending. This supersedes the v0.2.0 statement that holes are never filled.


## v0.3.1 — In-session undo / redo
Ctrl+Z undoes the last completed brush stroke; during a drag it cancels the current stroke instead. Ctrl+Shift+Z redoes an undone stroke. New strokes clear redo history. History stores affected vertex indices and before/after coordinates, up to 50 strokes or approximately 128 MiB, retaining at least the newest stroke. Enter commits the session; Esc restores the original session geometry. Reconstruction remains a separate Blender undoable operator. Blender runtime validation pending.


## v0.4.0 — Reference Mesh Hole Projection

1. Set reference mesh as Reference. In reference mesh Edit Mode select exactly one complete closed boundary edge loop; return to Object Mode.
2. Select target mesh as active object. Orient the viewport to face the hole from the desired outer side (orthographic recommended).
3. Reference Sculpt > Reference Mesh Hole Projection > Project reference mesh hole to target mesh.
4. The operator replaces the target mesh sculpt mask and vertex selection. In Sculpt Mode the mask marks the selected region (invert if you want to sculpt inside it); in Edit Mode use vertex selection. Ctrl+Z undoes the operation.

The boundary is projected into the current viewport. Each target mesh vertex inside the projected polygon is tested against the first target mesh BVH ray intersection. Hidden layers are excluded. No geometry is changed. One loop at a time; coarse meshes may leave gaps at the outline; no clipping or topology subdivision. Runtime in Blender not yet verified. Existing reconstruction flip and hole controls are also exposed in the panel.


## v0.4.1 — Projection margin

Set Projection margin (px) before projecting: positive expands, negative erodes, zero uses the original outline. Distance is measured to the projected polygon edges in viewport pixels; zoom affects physical width. First-hit target mesh visibility filtering remains active. Re-run to replace the previous mask; Ctrl+Z restores it. Runtime not yet tested in Blender.


## v0.4.2 — 日本語 / English

パネル上部の Language / 言語 で日本語（初期値）とEnglishを切り替えます。設定値と計算処理は共通です。日本語表示はパネル・設定名・選択肢・操作ボタンに対応します。内部エラーや一部ツールチップは英語のままです。

Switch the panel language at the top. Japanese is the default. Existing settings and algorithms are shared. Internal errors and some tooltips remain English. Blender runtime testing pending.


## v0.4.3 — 穴の一括投影 / Automatic boundary projection

参照メッシュを参照に指定し、作業メッシュをスカルプトモードにして投影ボタンを押します。閉じた境界ループを自動検出し、現在の視点から作業メッシュの最前面へ一括投影します。編集モードでの境界選択は不要です。内部的に一時的にオブジェクトモードに切り替えてマスクを書き込み、スカルプトモードへ戻ります。外周や裏側の参照メッシュ境界も閉ループなら候補になります。非閉鎖・分岐境界は除外します。実機未検証。

Set reference mesh reference, enter target mesh Sculpt Mode and project. All closed reference boundary loops in view are candidates; no manual edge selection. Temporarily switches to Object Mode to write the mask, then returns to Sculpt Mode. Outer rims and rear reference loops may also be included. Runtime untested.


## v0.4.4 — 非多様体選択から投影 / Selected boundaries

v0.4.3の自動全境界検出を廃止。参照メッシュの編集モードで選択解除後、Blender標準の非多様体選択（境界）を使用し、オブジェクトモードへ戻る。作業メッシュを選択してスカルプトモードに入り、投影する。選択済みの閉じた境界のみ対象。複数ループ対応。非境界の非多様体エッジや開いた・分岐した輪郭は対象外。実機未検証。

Select non-manifold boundary edges using Blender's native Edit Mode selection on reference mesh, return to Object Mode, then select target mesh and enter Sculpt Mode. Project only selected closed boundary loops, including multiple loops. Automatic selection from v0.4.3 is superseded. Runtime untested.


## v0.4.5 — 浮遊ゴミ除去 / Floating debris removal

作業メッシュを選択し、同じパネルの浮遊ゴミ除去を使用。最大面数と任意の最大面積（ワールド単位の二乗、0は無効）を指定するか、最大メッシュのみ残す。削除候補をマスク表示して確認後、削除を押す。最大連結成分は面数優先で保護。プレビューは既存マスクを置換する。頂点で接続された成分を判定するため、本体につながった突起は対象外。参照メッシュは変更しない。Undo登録あり。スカルプト時は一時的にオブジェクトモードへ移行。Dyntopo非対応。実機未検証。

Preview disconnected components as a sculpt mask before deleting. Largest component by face count is preserved. Optional world-area threshold is combined with face count. Preview replaces existing mask. Connected protrusions are excluded. Dyntopo unsupported; runtime untested.


## v0.5.0 — Mesh Bridge integration / メッシュブリッジ統合

同じReference Sculptパネルで使用。オブジェクトモードで対象メッシュを選択し、メッシュ間隔を設定、点の選択を開始。外周に沿って3点以上をクリック。番号・三角面プレビューを表示。再クリックまたはBackspaceで点を削除、Ctrl+Z / Ctrl+Shift+Zで点のUndo/Redo、Enterで別オブジェクトの三角面パッチを生成、Escでキャンセル。4点は従来の格子方式、その他は多角形三角形分割と共有辺の細分化。細分化上限あり。自己交差しない外周順を指定すること。自動接合なし。既存の参照ブラシ、再構築、マスク投影、浮遊ゴミ除去を保持。Blender実機未検証。

Object Mode, select target, pick 3+ points in boundary order. Numbered points, triangle preview, point undo/redo, Enter creates a separate patch, Esc cancels. No automatic welding. Runtime untested.


## v0.5.1 — 別メッシュ投影 / Mesh-to-mesh projection

参照ブラシとは独立した投影元・投影先メッシュの指定欄。非多様体境界を選択ボタンは投影元の境界辺のみを選択し、オブジェクトモードに戻る。手動選択も可。投影先を指定し、現在の視点で拡縮(px)を設定、投影範囲プレビューで橙色の候補頂点を表示。設定や視点変更後はプレビューボタンを再度押す。プレビューはマスクを変更しない。確定時は再計算し、投影先をアクティブにしてスカルプトモードへ移行し、既存マスクを置換。閉じた選択境界と投影先の最前面のみ対象。実機未検証。


## v0.5.2 — 折りたたみ式パネル / Collapsible sections

参照ブラシ、メッシュブリッジ、表面の再構築、別メッシュへの投影、浮遊ゴミの除去を個別に開閉できます。初期状態は参照ブラシのみ展開。日本語ラベルを自然な表現に変更。字形はBlenderのUIフォントに依存するため、日本語の字形が必要な場合はBlenderのインターフェイス言語を日本語に設定してください。アドオンはグローバルフォント設定を変更しません。実機未検証。


## v0.5.3 — ブラシ選択ボタン / Brush buttons

4種類のブラシを2×2のボタンから選択し、選択中のブラシを強調表示。開始ボタンで従来のオブジェクトモードのブラシ操作を開始。半径・強さ・計算方法などは折りたたみ式の「ブラシの設定」にまとめ、選択中のブラシに応じて項目を切り替えます。設定値の共有仕様は従来どおり。Blender標準スカルプトブラシへの登録ではありません。実機未検証。


## v0.5.4 — パネルの整理

表面の再構築をパネルから削除しました。復活できるよう内部コードは保持しています。現在のパネルは参照ブラシ、メッシュブリッジ、別メッシュへの投影、浮遊ゴミの除去の4機能です。曲率推定は参照ブラシ側で行います。実機未検証。


## v0.6.0 — 境界から直接投影・面の表裏

投影元はオブジェクトモードのまま、NumPyで面が1枚だけ接続する辺を検出。閉じた境界を橙色で表示し、現在の視点で全閉境界を投影対象とする。投影元の選択・マスク・形状は変更しない。拡大縮小とプレビューは従来どおり。投影先の最前面のマスクを置換する。背面の投影元境界が重なる場合も対象になり得る。処理は同期式で、大容量では待ち時間がある。

「面の表裏をそろえる」では対象のマスク値0.5以上の頂点だけで構成される面を対象に、クリック面を視点側に向け、共有辺でつながる面の向きを整合させる。離れた成分は視点方向で判定。非多様体辺を越えず、矛盾があれば中止。頂点位置は変更しない。Ctrl+Z対応のオペレーター。スカルプトモードから内部でオブジェクトモードに切り替える。実機未検証。


## v0.7.0 — 投影・抽出

投影元と投影先、拡大縮小(px)を指定し「マスク投影」を押す。閉境界の検出は内部で行い、プレビュー・確定ボタンは廃止。再投影はマスク全体を置換し、空の投影結果はマスクを解除する。Ctrl+Z対応。画面ピクセルのラスタ化、NumPyによる頂点の一括投影、候補頂点のみBVHレイ判定で高速化。ピクセル単位の近似で、境界・BVHキャッシュは未実装。同期処理のため大容量では待ち時間がある。

「マスク範囲を別メッシュに抽出」は投影先のマスク値0.5以上の頂点のみで構成される面を新規オブジェクトに複製する。元形状とマスクを保持し、座標・縮尺を維持。境界を横切る面は切断せず除外。新規メッシュのマスクは解除。穴埋め・リメッシュなし。元のスカルプトモードに戻る。Blender実機未検証。


## v0.7.1

投影レイの原点をメッシュ近傍に移し、直交投影の精度低下を軽減。可視判定の許容誤差を調整。空の結果では既存マスクを保持し、境界数・候補頂点数・可視頂点数をエラー表示する。実機未検証。


## v0.7.2 — 貫通マスク投影

最前面判定・BVH・レイキャストを廃止。現在の視点で穴の輪郭内に投影される頂点を、奥行き・面の表裏に関係なくマスクする（透視投影ではカメラ前方のみ）。既存マスクは再投影で置換し、空の結果では保持する。抽出・面の表裏をそろえる機能は維持。Blender実機未検証。


## v0.7.3

GPU深度バッファで表裏を問わず手前の面を描画し、投影候補頂点を近傍3×3ピクセルの深度と比較する。深度許容幅はシーン座標単位、初期値0.05。近接した複数層は許容幅や画面解像度によって含まれる可能性がある。GPU対応が必要。Blender実機未検証。


## v0.7.4 — 表面再構築を復活

折りたたみパネル「表面再構築」を復活。参照メッシュを指定し、対象の頂点を編集モードで6点以上選択してオブジェクトモードに戻り、「一枚の表面メッシュを生成」を押す。セルサイズ、深さの統計、表裏反転、穴埋め最大セル数、平滑化を設定可能。既存の再構築アルゴリズムは変更せず、元メッシュを保持して別メッシュを生成する。投影・抽出など既存機能は維持。実機未検証。


## v0.7.5 — ブラシ修正

マスク読み込みをfloat32に変更。参照半径内の頂点が不足する場合は最近傍最大32点にフォールバック（遠い参照を使う可能性あり）。ブラシが当たらない場合・頂点不足・全マスク保護時に警告。Pushは横方向のドラッグにも反応。従来通りオブジェクトモードでブラシ開始、左ドラッグ、Enter確定。実機未検証。


## v0.8.0 — スカルプト用参照ツール

旧ブラシ開始セッションを廃止。スカルプトモードのツールバーまたは参照ブラシパネルで4種類を選び、左ドラッグ、離して確定、Escでストローク取消。標準ツールに切り替え可能。Python APIの制約により内部ではストローク中のみObject Modeへ切り替え、終了時Sculpt Modeに戻す。ネイティブブラシではない。半径・強さはアドオン設定。Dyntopo、表示中のモディファイア、共有メッシュ、シェイプキー非対応。実機未検証（ツール登録、モード復帰、Undo、標準ブラシ共存を要確認）。他機能は維持。


## v0.8.1 — 境界曲面基準の投影

カメラ基準を廃止。閉じた境界に接する面の法線と頂点から局所二次曲面を推定し、正負両方向に探索する。最も近い適合三角形を起点に、穴の範囲・距離・法線軸の条件内で辺連結した面を取得する。投影先の法線反転は許容。探索距離初期値2.0、範囲拡大縮小初期値0、いずれもワールド座標単位。全閉境界を対象とする。急曲率、接続された複数層、粗いメッシュでは誤選択や欠落の可能性あり。元形状は変形しない。Blender実機未検証。


## v0.8.2
投影・抽出パネルに「マスク全解除」を追加。投影先のマスクをゼロにする。スカルプトモードでは標準のマスク全解除処理を使用し、オブジェクトモードではマスク属性を更新する。形状・抽出済みオブジェクトは変更しない。Undo対応のオペレーター。実機未検証。


## v0.8.3 — Undo
ブラシ4種、ブリッジ生成、表面再構築、マスク投影・解除・抽出、面の向き変更、ゴミ候補マスク・削除、選択メニューとブラシ選択に Blender の UNDO オペレーターを適用。操作中のブラシは Ctrl+Z で現在のストロークをキャンセル、ブリッジ点選択は既存の Ctrl+Z / Ctrl+Shift+Z を使用。確定後は Blender の標準履歴を使用。Global Undo が無効なら対象操作を開始せず警告する。直接編集する設定値・パネル開閉・一時描画・外部JSON出力は独自Undo対象外。モード切替を伴う操作の履歴順序、Redo、巨大メッシュの履歴保持は実機未検証。


## v0.8.4
面の表裏指定でワールド座標の頂点順から面の向きを直接計算し、クリック時の視線の逆方向と比較する。反転後にクリック面が表を向くことを検証してから保存する。面の向きオーバーレイを有効化。接続面の整合性を優先し、曲面全体を視点方向へ無理に反転しない。実機未検証。


## v0.8.5
表面再構築はマスク値0.5以上の頂点を入力にし、全頂点がマスクされた元の面を削除して、生成した三角形を同じメッシュに追加する。未マスク面を維持。生成成功後にBMesh上で置換し、最後に書き戻す。境界の自動溶接は行わないため隙間・重複が残る可能性あり。Object/Sculpt対応（内部モード切替）、UNDO、実機未検証。


## v0.9.0
内側基準球（複数可）と外側基準球（1個）を3Dカーソル位置に追加。球はEmptyで、G移動・削除・保存が可能。転写側Auto/Inner/Outerを選択。球の中心で局所法線の探索側を決め、穴の中心近くから対応面を探索。領域成長時の深度・法線角度による除外を撤廃。球の半径は判定に使わない。縁の手動指定・全体の内外分類・仮想面生成・高速化は未実装。接続した別層へ漏れる可能性あり。Blender実機未検証。


## v0.9.2
投影先の編集モードで縁の辺を選択して登録、Object Modeで内外基準球を配置して内外面を分類・更新。縁を越えない面接続で分類しFACE属性mrs_sideに保持。内外が接続する場合は追加の縁が必要。球移動・形状変更後は手動で再分類。穴境界を局所平面上の塗りつぶし仮想領域にラスタ化し、頂点の内外判定を高速化。解像度最大辺1024、余白は近似的な矩形膨張収縮。全体BVHと穴ごとの全頂点走査は残る。任意の手描きマスク転写は未実装。実機未検証。


## v0.9.3
投影先を選択しSculpt Modeで「縁を点打ち指定」。クリックで頂点に吸着し、A*でメッシュ辺の最短経路を接続。番号と閉ループをプレビュー。Ctrl+Z/Shift+Ctrl+Z、Backspace、点再クリック、Enter確定、Esc取消。複数ループを追加可能、全解除ボタンあり。分類は再実行が必要。密なメッシュでは経路探索が重くなる可能性があり、最短経路が意図した縁から外れる場合は点を追加する。Dyntopo・表示中のモディファイア非対応。Blender実機未検証。


## v0.9.4
マスク全解除を作業中メッシュ用と投影先用に分離。Sculpt Modeでは一時的にObject Modeに切り替え、非表示頂点を含む全.sculpt_mask値をゼロにし、Sculpt Modeへ復帰。面グループ・縁・形状は変更しない。Dyntopo・共有メッシュ非対応。実機とUndo履歴は未検証。


## v0.10.0
旧投影UIを3Dクリッピング・領域抽出に置換。ベースの閉じた境界を局所平面にラスタ化し、作業メッシュの許容頂点を保存。ONでは範囲外を非表示にし、標準Sculpt Maskブラシで手塗り。OFFで元の非表示状態を復元。生成時にマスクは塗らない。全層が候補になるため手塗りで面を選ぶ。境界をまたぐ面は非表示、曲がった穴では近似誤差あり。ON/OFF時のみモード切替。色付き領域表示・半透明表示は未実装。トポロジー変更前にOFFにすること。旧基準球等の内部コードは残るがUIから撤去。実機未検証。


## v0.10.1
非表示方式を廃止。旧版の非表示バックアップはクリッピング操作時に復元。生成は許容属性のみ保存し、手塗り後に「手塗りマスクを範囲内に制限」で範囲外をゼロ化。ON時の抽出も許容範囲との積集合。標準ブラシのリアルタイム制限は未実装。実機未検証。


## v0.11.0
マスク描画範囲・領域抽出パネルに専用Sculptツールを追加。範囲生成後に選択しドラッグ、Ctrlで消去。許容頂点のみKDTreeで検索し、ストローク中は黒点プレビュー、終了時にObject Mode経由でマスク属性へ反映。境界線は独立したPOLY Curveとして生成、太さ指定可能。標準ブラシは制限されない。専用ブラシは局所球範囲なので近接した裏面も塗る可能性がある。KDTree再構築とモード切替は毎ストロークあり、高密度メッシュで重い可能性。実機未検証。


## v0.12.0
描画可能領域を半透明オレンジ、手塗り領域を黒い面でGPU表示。専用ブラシはセッション内の配列とKDTreeを再利用し、ストローク中・終了時ともモード切替なし。抽出時に配列を参照。専用ツールのCtrl+Z/Shift+Ctrl+Zで履歴操作。マスクはセッション内のみで、再起動・範囲再生成で失われる。形状編集と併用せず、抽出前に保存すること。面の表示は全頂点が閾値以上の三角形単位。高密度メッシュでのGPU更新速度、深度表示、Blender実機動作は未検証。


## v0.13.0
①ベースの非多様体境界を標準Edit Modeで選択、②選択頂点をSculptマスク化、③隣接辺単位で拡大縮小、④作業メッシュを選択してクリップ生成。マスクされた境界の穴内部と、最近傍ベース頂点がマスクされた作業頂点を許容。最近傍判定は距離制限なしの近似で高密度メッシュでは重い可能性。クリップ未生成でも専用ブラシ起動可能。境界線オブジェクトUI撤去。実機未検証。


## v0.14.0 — 重複保護方式
ベースと作業メッシュを指定し、作業メッシュをアクティブにする。重複判定距離（ワールド座標単位、初期値0.5）以内にベースの三角形表面がある作業頂点を標準スカルプトマスクで保護する。標準マスクブラシ、拡大縮小、反転で調整し、非マスク頂点だけで構成される面を別メッシュに抽出。穴境界検索、仮面、専用クリップブラシは不要。元形状は変更しない。距離のみで判定するため薄い壁の裏面や位置ずれに注意。全頂点のBVH最近傍検索は高密度データで時間がかかる可能性。Blender実機未検証。旧版の操作説明は履歴。


## v0.14.1
抽出時の重複幅（段数）を追加（初期値3、0〜100）。非保護頂点から隣接辺を指定段数だけ拡張し、拡張範囲に1頂点でも接する元の面を丸ごと残す。0でも接する面を残す。元マスクと元形状は変更しない。段数は物理距離ではなくメッシュ密度に依存。実機未検証。


## v0.14.2
マスク輪郭幅（両側・段数、初期値3）を追加。マスク値0.5をまたぐ辺の両端から隣接頂点へ対称に拡張する。輪郭帯生成ボタンは独立属性に保存し頂点数を報告（専用色表示なし）。抽出時は現在のマスクから輪郭帯を再計算し、マスク部分または非マスク部分に共通の帯を加えて、接する面を残す。反転しても二値境界は同じ（値が厳密に0.5の頂点は例外）。元マスクは変更しない。実機未検証。


## v0.15.0
深さ・横方向制限を個別に有効化できる（初期値各5、ワールド座標単位）。最近傍三角形の法線方向と接平面方向に変位を分解する近似。三角形内部への最近傍点では横方向成分がほぼゼロとなるため、主に端部で横制限が働く。設定変更後は重複保護マスクを再生成。距離除外は独立属性として保持し反転・輪郭拡張でも抽出しない。確認ボタンで抽出予定面のみ表示、全表示で非表示解除（既存の非表示状態は置換）。元形状を削除しない。実機未検証。


## v0.16.0
参照メッシュ全選択 → 近接面投影マスク → 反転 → 閉じた境界表示 → 境界基準で限定 → 表示確認 → 抽出。各操作は独立。境界対応距離0.5、輪郭余白1、奥行き2（ワールド座標単位、後二者は個別無効化可）。境界の局所近似平面で内外判定し、最近傍三角形を起点に境界支持数の多い連結領域を採用。限定の再実行は初回限定前のマスクを利用。再投影でリセット。穴モードでは旧輪郭帯の追加を無効化。開いた境界、強い曲面、外周、近接した複数層では誤選択の可能性あり。境界表示はプレビュー、限定時に再検出する。元形状は保持。Blender実機未検証。


## v0.17.0
⑤を表面経路方式に変更。参照境界の最近傍頂点を順に接続し、閉じた輪郭をマスク。輪郭に隣接する連結領域を探索し、反転マスクの密度が高い側を内側候補として全体を塗りつぶす。余白は表面経路距離で拡張。奥行きは輪郭経路探索に使用し、内部の深さ制限は行わない。自己交差・経路欠損は警告し、内外分離不能時は輪郭のみ残す。横幅制限OFFでは追加余白なし。大規模メッシュでは経路・連結探索に時間がかかる場合あり。Blender実機未検証。


## v0.17.1
⑤にステータスバーの工程・概算進捗表示とEsc中断を追加。タイマーで経路探索・連結探索を分割実行し、最終反映までマスクを書き換えない。BVH構築など単一の同期処理中は表示更新・中断が遅れる場合あり。Blender実機未検証。


## v0.18.0
⑤を簡略化。参照境界の最近傍三角形を必ずマスクし、表面距離で余白を追加。反転済みマスクのうち、その領域に接続する頂点のみ保持する。輪郭経路生成・平面投影・内外再判定を廃止。奥行き制限は最近傍距離の追加上限として使用。横幅制限OFFは余白なし。対応なしの場合は元マスクを保持。部分的な対応失敗では未対応領域が除外される可能性がある。接続したゴミや既存マスクの欠けは自動修復しない。進捗・Esc中断維持。Blender実機未検証。


## v0.18.1 — 既存表面上のマスク除外
⑤の後、または手動マスク調整後に「既存表面上のマスクを除外」を実行。参照三角形への最近傍点が法線方向の投影に一致するマスク頂点（値0.5以上）を解除する。上方向2、下方向1、境界保護幅0.15（ワールド座標単位、初期値）。上下は参照面の法線基準。保護幅0で境界保護なし。元形状は削除・変更しない。進捗表示、Esc中断、Global Undo有効時のUndoに対応する設計。⑤を再実行すると限定前の保存マスクから再計算するため、必要なら除外を再実行する。最近傍面のみを検査する近似のため、複雑な境界では除外漏れ、薄い壁や法線の不整合では誤判定の可能性がある。従来の浮遊ゴミ除去はパネルから撤去（コードは保持）。リメッシュ・穴埋めは追加しない。Blender実機未検証。


## v0.19.0 — 距離上限なしのマスク除外・機能整理

CTのマスク頂点（値0.5以上）ごとにZEISSの最近傍三角面上の点をBVHで検索。上方向・下方向の距離上限、厳密な垂直投影条件を撤廃し、内部の三角形の辺・頂点への最近傍も許容する。開いた境界と設定した境界保護幅、法線の内積が-0.5未満の強い逆向き面を保護する。反対側の壁の誤判定を抑える近似であり、正常な面の過剰解除や荒れたCTの解除漏れを完全に防ぐものではない。マスクのみ更新し、元形状は変更しない。標準マスク拡大・縮小・反転、表示確認、抽出、進捗・Esc、Undoを維持。独自参照ブラシ4種、専用マスクブラシ、ブラシ設定、設定JSON出力、表面再構成を削除。標準Blenderブラシ、メッシュブリッジ、面の表裏は維持。Blender実機未検証。


## v0.20.0 — 2メッシュの境界線接合

編集モードでZEISS・CTの境界辺を別々に登録し、既存面の辺の向きと弧長を利用して異なる頂点数の境界間を三角形で接続。開いた線・閉じた輪に対応し、閉ループの対応位置は左右矢印キーで調整可能。GPUプレビュー・Enter確定・Esc中断。任意の平滑化では追加した接合部中点のみ移動し、元の頂点は固定。確定後は元の両メッシュと接合面が共有頂点でつながる新規オブジェクトを生成し、元オブジェクトは保持・非表示。追加面にmrs_bridge_patch属性を付与。従来の点打ちパッチ、マスク抽出、面の表裏指定を維持。自己交差・全体の閉鎖性は保証しない。材質・UV等の属性転写なし。Blender実機未検証。


## v0.21.0 — 面の抽出ウィザード

縦に全操作を並べていたマスク描画範囲・領域抽出パネルを「面を抽出」ボタンと9段階の作業パネルに変更。Blenderのcall_panelで小窓を開く設計（開けない場合はサイドバーで継続）。小窓とサイドバーでステップを共有し、操作・設定は現段階のものだけを表示。次へ・戻る・先頭・終了を明示的に操作。処理の自動実行や自動進行は行わず、長時間処理の完了確認後に移動する。マスク判定・抽出・境界接合のアルゴリズムは変更なし。Blender実機でのポップアップ表示・モード切替・Undoは未検証。


## v0.22.0 — 抽出後のゴミ取りを独立

面の抽出ウィザードから既存表面上のマスク除外を外し、8ステップに整理。独立した5ステップのゴミ取りを追加。抽出結果を自動登録し、全頂点から残すマスクを生成する。元の距離上限なしの判定、境界保護、逆向き法線保護を維持。残す面と除去面の表示は出力と同じ基準で、全頂点が非マスクの面を除去する。別の_Cleanオブジェクトを生成し元形状は保持。ゴミ取り側では抽出輪郭帯を追加しない。元の抽出設定・対象は独立して保持。Blender実機未検証。


## v0.22.1 — アドオン登録エラーの修正

メッシュブリッジのGPU描画コールバック名がBlender Operatorの予約メソッド draw と衝突していた問題を修正。_draw_preview に改名し、描画ハンドラ登録先も変更。抽出・ゴミ取り・接合の処理内容は変更なし。Operatorメソッドの引数数をソース上で確認済み。Blender実機での登録は未検証。


## v0.22.2 — ゴミ取りの法線保護を選択可能に

ゴミ取りの第2段階に「反対向きの面を保護（法線）」を追加。初期値ONは従来通り。OFFではCT頂点法線の逆向き判定をスキップし、荒れた法線を持つゴミも除去候補にする。境界保護、マスク拡大・縮小、表示確認、出力時の面保持条件は変更なし。設定変更後はゴミ判定を再実行する。内壁の誤除去に注意。Blender実機未検証。


## v0.23.0 — 推定表面ガイド

独立した推定表面ガイドを追加。ZEISSの閉境界を固定し、周辺リングからロバスト二次曲面を近似（必要時は平面）。制約付きDelaunay三角形化と境界残差の緩和で別メッシュを生成。GPUの半透明表示、色、不透明度、CT越し表示、ワイヤー、削除。CTの局所投影軸距離による近傍・内側・外側マスク、既存マスクへの追加、標準マスク調整。抽出／ゴミ取り結果を作業CTへ自動登録。自動変形なし。既存の抽出、ゴミ取り、接合アルゴリズムは維持。Blender実機未検証。


## v0.24.0 — 穴の境界ツールの独立・統合

共通の「穴の境界」に全穴のプレビュー、個別穴の登録、境界線カーブ生成と管理、推定表面ガイドとマスクを集約。面の抽出ウィザードから境界表示のステップを外し7段階に整理。抽出の境界限定処理は従来通り全閉境界を自動検出。曲面推定・マスク・ゴミ取り・接合アルゴリズムは変更なし。境界カーブは全穴／登録した1穴、太さ、表示、削除に対応。Blender実機未検証。


## v0.25.0 — マウスオーバー説明と面の表裏指定

全37個の独自Operatorに日本語のツールチップを追加し、設定プロパティにも説明を設定。面の表裏指定は従来の連続面整合を初期値として維持し、個々の面をクリック時の視点方向にそろえる方式、マスクに接する面も対象とする設定、表裏表示トグルを追加。頂点の位置は変更しない。視点方向方式は局所面用で、隣接面の整合を保証しない。Blender実機未検証。


## v0.26.0 — クリックした面の法線を基準に統一

面の表裏指定を、クリックしたポリゴンの実際の幾何法線に対して逆向きのマスク対象面のみ反転する方式へ変更。視点方向・連続面方式は削除。基準面は同じメッシュのマスク外でも可。マスクに接する面も対象とする設定を初期値に変更。頂点移動なし。ツールチップを更新。Blender実機未検証。


## v0.27.0 — 色分け

独立した色分けメニューを追加。A/B原本・A'/B'修正後を登録し各欄の右で出力色を設定。任意の最終統合メッシュにも対応。三角面の複数点を距離・法線で照合して5分類の材質、色属性、面ごとの由来IDを保存した新規メッシュを生成。色のみの更新も可能。未指定の最終形状はA'・B'の非溶接結合。元データを保持。Blender実機未検証。


## v0.28.0 — 作業中の比較色と常設ワークフロー

色分けを登録・比較・確認更新・統合出力の4工程に分割。ZEISSまたはCTの1ペアのみで比較可能。作業メッシュに専用色属性と面分類IDを保存し、Solid頂点色表示・非表示・再計算・色のみ更新に対応。形状・既存材質は変更しない。抽出・ゴミ取りは通常のサイドバー表示に変更し、一時的な小窓は任意とした。小窓自体が閉じるBlenderの挙動は変更していない。Blender実機未検証。
