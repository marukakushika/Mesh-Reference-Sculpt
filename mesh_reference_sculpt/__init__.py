bl_info={'name':'Mesh Reference Sculpt','author':'Mesh Reference Sculpt contributors','version':(0,34,6),'blender':(4,2,0),'location':'View3D > Sidebar > Reference Sculpt','category':'Sculpt'}
import bpy, numpy as np, json, time
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree
from bpy_extras import view3d_utils as vu
from bpy.props import *
import gpu
from gpu_extras.batch import batch_for_shader


# Shared progress UI for long operators. Blender data is accessed only on the main thread.
_mrs_jobs = {}

def mrs_progress_text(job, ja=True):
    p=job['progress']
    elapsed=time.monotonic()-job['start']
    if p<2 or elapsed<.25:
        eta='残り時間を計算中' if ja else 'Estimating time'
    else:
        remaining=max(0,int(np.ceil(elapsed*(100-p)/p)))
        stamp=f'{remaining//60}m {remaining%60:02d}s' if remaining>=60 else f'{remaining}s'
        eta=('残り 約 ' if ja else 'About ')+stamp+('' if ja else ' left')
    return f'{p:.0f}%  |  {eta}'

def mrs_progress_redraw(c):
    if c.window and c.window.screen:
        for area in c.window.screen.areas:
            if area.type in {'VIEW_3D','STATUSBAR'}: area.tag_redraw()

def mrs_progress_execute(self,c):
    if not c.window or bpy.app.background:
        work=self._process(c)
        try:
            while True: next(work)
        except StopIteration as done: return done.value or {'CANCELLED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
    key=c.window.as_pointer()
    if key in _mrs_jobs:
        self.report({'WARNING'},'処理中です / Another operation is running'); return {'CANCELLED'}
    self._mrs_key=key; self._work=self._process(c)
    self._timer=c.window_manager.event_timer_add(.02,window=c.window)
    _mrs_jobs[key]={'start':time.monotonic(),'progress':0.,'label':self.bl_label,'stage':'準備中 / Preparing'}
    c.window_manager.progress_begin(0,100)
    if not getattr(self,"_mrs_already_modal",False): c.window_manager.modal_handler_add(self)
    mrs_progress_redraw(c)
    return {'RUNNING_MODAL'}

def mrs_progress_finish(self,c):
    key=getattr(self,'_mrs_key',None)
    if key not in _mrs_jobs: return
    _mrs_jobs.pop(key,None)
    c.window_manager.event_timer_remove(self._timer)
    c.window_manager.progress_end()
    if c.workspace: c.workspace.status_text_set(None)
    mrs_progress_redraw(c)

def mrs_progress_cancel(self,c):
    try: self._work.close()
    finally: mrs_progress_finish(self,c)

def mrs_progress_modal(self,c,event):
    if event.type=='ESC' and event.value=='PRESS':
        if getattr(self,'_mrs_no_cancel',False): return {'RUNNING_MODAL'}
        mrs_progress_cancel(self,c)
        self.report({'INFO'},'処理を中断しました'); return {'CANCELLED'}
    if event.type!='TIMER': return {'RUNNING_MODAL'}
    try:
        job=_mrs_jobs[self._mrs_key]
        end=time.monotonic()+.045
        while True:
            prev_stage=job["stage"]
            progress,label=next(self._work)
            job['progress']=max(job['progress'],min(99.9,float(progress)))
            job['stage']=label
            job['no_cancel']=getattr(self,'_mrs_no_cancel',False)
            if time.monotonic()>=end or label!=prev_stage or job['progress']>=98: break
        c.window_manager.progress_update(job['progress'])
        text=mrs_progress_text(job,c.scene.mrs.language=='JA')
        if c.workspace: c.workspace.status_text_set(f'{job["stage"]} | {text}'+('' if job.get('no_cancel') else ' | Esc: Cancel'))
        mrs_progress_redraw(c)
        return {'RUNNING_MODAL'}
    except StopIteration as done:
        mrs_progress_finish(self,c); return done.value or {'CANCELLED'}
    except Exception as ex:
        try: self._work.close()
        finally: mrs_progress_finish(self,c)
        self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRSSettings(bpy.types.PropertyGroup):

    provenance_step: IntProperty(default=0,min=0,max=3,description='色分けの作業工程。比較と統合出力を切り替える')
    compare_pair: EnumProperty(items=[('A','基準メッシュ（A → A修正後）','基準メッシュの原本と修正後を比較'),('B','作業メッシュ（B → B修正後）','作業メッシュの原本と修正後を比較')],default='A',description='比較する原本と作業メッシュの組み合わせ')
    compare_display: PointerProperty(type=bpy.types.Object,description='現在比較色を表示している作業メッシュ')
    compare_old_color_type: StringProperty(default='MATERIAL',options={'SKIP_SAVE'})
    compare_old_orientation: BoolProperty(default=False,options={'SKIP_SAVE'})
    show_provenance: BoolProperty(default=False,description='修正前後の4メッシュを比較して由来を色分けする')
    provenance_a: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description='A: 基準メッシュ修正前の原本')
    provenance_b: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description='B: 作業メッシュ修正前の原本')
    provenance_ap: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="A': 基準メッシュ穴埋め・形状修正後")
    provenance_bp: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="B': 作業メッシュ抽出・形状修正後")
    provenance_final: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description='任意：接合済み最終メッシュ。指定時はその形状をコピーして色分けする。未指定時は修正後2メッシュを一つのオブジェクトにまとめる')
    provenance_output: PointerProperty(type=bpy.types.Object,description='直前に生成した色分け済みメッシュ')
    provenance_color_a: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,default=(.18,.50,.8),description='基準メッシュの原本と幾何形状が一致する面の色')
    provenance_color_b: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,default=(.44,.31,.68),description='作業メッシュの原本と幾何形状が一致する面の色')
    provenance_color_ap: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,default=(.9,.55,.14),description='基準メッシュ修正後に追加・変形されたと推定する面の色')
    provenance_color_bp: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,default=(.83,.25,.40),description='作業メッシュ修正後に追加・変形されたと推定する面の色')
    provenance_color_unknown: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,default=(.45,.45,.45),description='修正後2メッシュのどちらにも対応しない面、または由来が曖昧な面の色')
    provenance_tolerance: FloatProperty(default=.05,min=.000001,precision=5,description="修正前の三角面までの最大距離。大きくすると小さな形状差を一致扱いにし、小さくすると微差も検出。変更後は再計算・再出力。単位：ワールド座標単位（mm固定ではない）")
    provenance_match: FloatProperty(default=.1,min=.000001,precision=5,description="最終統合面をA'またはB'に対応させる最大距離。大きいほど離れた面も対応し、小さいほど不明が増えやすい。変更後は再出力。単位：ワールド座標単位（mm固定ではない）")
    provenance_tie: FloatProperty(default=.005,min=0,precision=5,description="最終面とA'・B'の距離差の閾値。大きいほど由来不明を広く判定。0でも同距離なら不明。変更後は再出力。単位：ワールド座標単位（mm固定ではない）")
    provenance_use_normals: BoolProperty(default=False,description='OFFは三角面までの距離のみ。ONは法線角度も比較する。位置が近くても角度差で修正扱いになる場合がある。変更後は再計算・再出力')
    show_numeric_help: BoolProperty(default=True,description='数値の下に増減の効果を表示。OFFでもマウスオーバーで詳細を確認可能')
    provenance_normal: FloatProperty(default=30,min=0,max=90,description="法線比較ON時の角度許容差（度）。大きいほど角度差を許容。表裏反転だけは区別しない。変更後は再計算・再出力")
    show_clone: BoolProperty(default=False,description='画像編集のコピースタンプのように表面の凹凸を転写する独立ツール')
    clone_source: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description='任意のコピー元メッシュ。空欄なら現在の作業メッシュ自身。コピー元はCtrlクリック時の形状を保持')
    clone_radius: FloatProperty(default=1.0,min=.000001,precision=4,description='ブラシの半径（ワールド座標単位）。大きいほど広い範囲を転写する。実行中は [ / ] で変更可能')
    clone_strength: FloatProperty(default=1.0,min=0,max=1,subtype='FACTOR',description='凹凸の転写率。1は目標の凹凸に合わせ、0は変形なし。小さくすると元の形状を多く残す。マスクと境界のぼかしも反映')
    clone_falloff: FloatProperty(default=.25,min=0,max=1,subtype='FACTOR',description='ブラシ半径に対する境界ぼかし帯の割合。0はぼかしなし、1は中心から外周まで滑らかに減衰。大きいほど広くなじませる')
    clone_depth: FloatProperty(default=2.0,min=.000001,precision=4,description='コピー元と転写先の基準接平面から法線方向へ探索する片側の最大距離（ワールド座標単位）。大きいほど深い凹凸も対象になるが別の壁を拾いやすい。小さいと深い凹凸はスキップ')
    clone_protect_mask: BoolProperty(default=True,description='ONで既存スカルプトマスクを保護。完全マスク頂点は移動せず、部分マスクは転写量を減らす')
    show_bridge: BoolProperty(default=False,description="境界線接合と点打ちパッチの設定を展開します")
    show_projection: BoolProperty(default=False,description="領域抽出の設定を表示します")
    workflow_active: BoolProperty(default=False,options={'SKIP_SAVE'},description="面抽出パネルの開閉")
    extraction_rim_ref: PointerProperty(type=bpy.types.Object,description='画面から選んだ抽出用境界の基準メッシュ')
    extraction_rim_data: StringProperty(default='',description='画面から選択した閉じた穴の境界')
    extraction_region_target: PointerProperty(type=bpy.types.Object,description='現在の領域指定先作業メッシュ')
    extraction_region_source: PointerProperty(type=bpy.types.Object,description='領域生成時の基準メッシュ')
    extraction_batch_ref: PointerProperty(type=bpy.types.Object,description='自動抽出時の基準メッシュ')
    extraction_batch_data: StringProperty(default='',description='自動抽出時の全穴境界')
    extraction_filled_target: PointerProperty(type=bpy.types.Object,description='一括塗りを完了した作業メッシュ')
    extraction_region_signature: StringProperty(default='',description='領域生成時の輪郭・余白設定')
    extraction_margin: FloatProperty(default=0,precision=4,description='輪郭から横に広げる幅だけを指定。正で拡大、負で縮小。ワールド座標単位。塗りつぶしは常に100%。奥行き・面の向きは判定しない')
    show_boundary: BoolProperty(default=False,description="共通の境界検出・カーブ・推定面を展開します")
    show_boundary_curve: BoolProperty(default=False,description="境界線を別カーブとして生成する設定を展開します")
    show_guide_mask: BoolProperty(default=False,description="推定面を基準とした距離マスクの設定を展開します")
    boundary_curve_color: FloatVectorProperty(size=3,subtype='COLOR',min=0,max=1,get=lambda self:boundary_curve_color_get(self),set=lambda self,value:boundary_curve_color_set(self,value),description='境界線カーブのオブジェクト色・マテリアルのベースカラー・ビューポート色を同時に更新する')
    boundary_curve_object: PointerProperty(type=bpy.types.Object,description="直前に生成した境界カーブ")
    boundary_curve_scope: EnumProperty(items=[('ALL','All / 全穴',''),('ONE','Registered / 登録した穴','')],default='ALL',description="全ての閉じた穴、または登録した1穴をカーブにします")
    cleanup_active: BoolProperty(default=False,options={'SKIP_SAVE'},update=lambda self,context:cleanup_panel_changed(self,context),description="ゴミ取りパネルの開閉")
    cleanup_step: IntProperty(default=0,min=0,max=4,options={'SKIP_SAVE'},description="現在のゴミ取り工程")
    cleanup_source: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="重複を判定する基準メッシュ。形状は変更しません")
    cleanup_target: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="ゴミ取りを行う抽出済み作業メッシュ。別オブジェクトを出力します")
    cleanup_ready: BoolProperty(default=False,options={'SKIP_SAVE'},description="ゴミ判定の完了状態")
    cleanup_ready_target: PointerProperty(type=bpy.types.Object,options={'SKIP_SAVE'},description="判定済みの作業対象")
    cleanup_ready_source: PointerProperty(type=bpy.types.Object,options={'SKIP_SAVE'},description="判定時の基準")
    show_guide: BoolProperty(default=False,description="半透明の推定面ガイドと生成設定を展開します")
    guide_source: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH' and not obj.get('mrs_surface_guide'),update=lambda self,context:boundary_source_changed(self,context),description="境界を検出する基準メッシュ。変更時は個別穴の登録を解除します")
    guide_target: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="推定面を見ながら修正する作業メッシュ。距離マスクの対象です")
    guide_object: PointerProperty(type=bpy.types.Object,description="現在の推定表面ガイド")
    guide_boundary_data: StringProperty(default='',description="登録した穴の境界情報")
    guide_dirty: BoolProperty(default=True,description="推定面の再生成が必要かどうか")
    guide_rings: IntProperty(default=5,min=1,max=30,update=lambda self,context:setattr(self,'guide_dirty',True),description="境界から隣接頂点をたどる段数。増やすと広域の曲率を反映、小さくすると穴近傍を優先。広域が必ずしも正確とは限らない。推定面を再生成")
    guide_resolution: IntProperty(default=32,min=4,max=100,update=lambda self,context:setattr(self,'guide_dirty',True),description="穴の長辺方向の分割数の目安。増やすと細かな三角面と負荷が増える。実測精度は上がらない。推定面を再生成")
    guide_visible: BoolProperty(default=True,description="推定面の半透明オーバーレイを表示・非表示にします")
    guide_color: FloatVectorProperty(subtype='COLOR',size=3,min=0,max=1,default=(.12,.85,.65),description="推定面ガイドの単色表示。信頼度ではありません")
    guide_alpha: FloatProperty(default=.35,min=.02,max=1,subtype='FACTOR',description="不透明度（0〜1、1で不透明）。大きいほど濃く、小さいほど作業メッシュが透ける。即時反映、形状・判定に影響なし")
    guide_xray: BoolProperty(default=True,description="作業メッシュの奥にある推定面も透過表示します")
    guide_wire: BoolProperty(default=False,description="推定面の三角形の辺を追加表示します")
    guide_mask_mode: EnumProperty(items=[('NEAR','Near / 近傍','Protect points within tolerance'),('OUTER','Outside / 外側','Protect points beyond tolerance on normal side'),('INNER','Inside / 内側','Protect points beyond tolerance on opposite side')],default='NEAR',description="近傍・外側・内側のどの作業メッシュの頂点を保護するか指定します")
    guide_tolerance: FloatProperty(default=.15,min=0,precision=4,description="推定面から投影軸に沿う許容距離。大きくすると近傍モードの保護帯が広がり、内外モードの保護開始位置は遠くなる。探索距離以下に設定しマスク再生成。単位：ワールド座標単位（mm固定ではない）")
    guide_reach: FloatProperty(default=2.,min=.000001,precision=4,description="推定面を探す片側の最大距離。大きいほど遠い作業メッシュも対応するが裏面を巻き込みやすい。マスク再生成。単位：ワールド座標単位（mm固定ではない）")
    guide_flip: BoolProperty(default=False,description="推定面の内側・外側の判定方向を反転します")
    guide_keep_mask: BoolProperty(default=False,description="ONなら既存マスクに追加。OFFなら対応範囲内を更新。範囲外は維持")
    orient_scope: EnumProperty(items=[('FULL','マスク内のみ / Full','全頂点がマスクされた面のみ'),('TOUCH','マスクに接する面も / Touch','1頂点でもマスクされた面を含む。マスク端の反転漏れ対策')],default='TOUCH',description='対象面の選択条件。マスク値0.5以上の頂点を含む面、または全頂点がマスクされた面を対象にします')
    show_orientation: BoolProperty(default=False,description="面の表裏をそろえる設定を展開します")
    show_debris: BoolProperty(default=False,description="連結成分のゴミ取り設定を展開します")
    projection_side: EnumProperty(items=[('AUTO','Auto',''),('INNER','Inner',''),('OUTER','Outer','')],default='AUTO',description="投影対象の面の側を選択します")
    extract_overlap_steps: IntProperty(default=3,min=0,max=100,description="マスク境界の両側に追加する隣接頂点段数。増やすと接合用重なり増。0で追加なし。穴境界限定モードの抽出時は追加しない。輪郭確認・抽出を再実行")
    hole_match: FloatProperty(default=.5,min=.000001,precision=4,description="基準メッシュの穴境界点から近い作業メッシュの三角面を探す最大距離。増やすとズレた面にも対応するが別の面を拾いやすい。境界限定を再実行。単位：ワールド座標単位（mm固定ではない）")
    hole_depth: FloatProperty(default=2,min=0,precision=4,description="基準メッシュ境界点と作業メッシュの対応面の距離上限。増やすと遠い対応を許容。境界対応距離と両方有効なら小さい方が実質上限。境界限定を再実行。単位：ワールド座標単位（mm固定ではない）")
    purge_boundary: FloatProperty(default=.15,min=0,precision=4,description="穴の内部は常に保護。値を大きくすると輪郭の外側にも保護幅を広げる。ゴミ判定を再実行。単位：ワールド座標単位（mm固定ではない）")
    cleanup_protect_normals: BoolProperty(name='Protect opposite-facing walls',description="ONは強く逆向きの法線を持つ作業メッシュを保護。OFFは向きに関係なく判定します。内壁の誤除去に注意",default=True,update=lambda self,context:setattr(self,'cleanup_ready',False))
    hole_limit_margin: BoolProperty(default=True,description="境界に沿う余白を有効にします")
    hole_limit_depth: BoolProperty(default=True,description="境界対応の奥行き制限を有効にします")
    limit_depth: BoolProperty(default=True,description="奥行き制限を有効にします")
    max_depth: FloatProperty(default=5,min=0,precision=4,description="旧設定。現在の処理では参照されず、数値を変えても結果に影響しない")
    limit_lateral: BoolProperty(default=True,description="横方向の距離制限を有効にします")
    max_lateral: FloatProperty(default=5,min=0,precision=4,description="旧設定。現在の処理では参照されず、数値を変えても結果に影響しない")
    overlap_distance: FloatProperty(default=.5,min=.000001,precision=4,description="作業メッシュの頂点から基準メッシュ三角面までの最大距離。増やすと投影マスクが増え、反転後の残す候補は減る。投影からやり直す。単位：ワールド座標単位（mm固定ではない）")
    base_mask_steps: IntProperty(default=3,min=1,max=100,description="標準マスクの拡大・縮小の繰り返し回数。増やすと一度に広く変化。実距離ではなくメッシュ密度依存。次の操作に反映")
    show_mask_region: BoolProperty(default=True,description="マスク範囲の表示")
    boundary_width: FloatProperty(default=.05,min=.000001,description="新規境界カーブの半径（直径は2倍）。増やすと太くなる。カーブを再生成。生成済みカーブの太さは別欄で即時調整。単位：ワールド座標単位（mm固定ではない）")
    projection_search: FloatProperty(name='Search distance',default=2.0,min=.000001,soft_max=20,description="旧設定。現在の処理では参照されず、数値を変えても結果に影響しない")
    projection_margin_world: FloatProperty(name='Surface margin',default=0.0,soft_min=-5,soft_max=5,description="旧クリッピングの投影輪郭の余白。正で拡大、負で縮小、0で余白なし。次の実行に反映。単位：ワールド座標単位（mm固定ではない）")
    projection_depth: FloatProperty(name='Depth tolerance',default=.05,min=.000001,soft_max=2,precision=5,description="旧設定。現在の処理では参照されず、数値を変えても結果に影響しない")
    projection_source: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="面抽出の基準メッシュ。選択範囲を作業メッシュへ投影します")
    projection_target: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="面抽出の作業メッシュ。アクティブにして使用します")
    bridge_a: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="基準メッシュ側の接合境界が登録されたメッシュ")
    bridge_b: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH',description="接合相手の作業メッシュ。穴の境界はプレビュー中にクリックして選ぶ")
    bridge_a_data: StringProperty(default='',description="基準メッシュ側の登録境界情報")
    bridge_b_data: StringProperty(default='',description="作業メッシュ側の登録境界情報")
    bridge_smooth: IntProperty(default=0,min=0,max=10,description="追加した内部頂点だけを平滑化する回数。0は平滑化なし。既存境界は固定。次の穴埋めに反映")
    bridge_spacing: FloatProperty(default=.5,min=.00001,soft_max=10,precision=4,description="穴埋め・点打ちパッチの分割間隔の目安。小さいと面数増、大きいと粗くなる。分割上限あり。次の面生成に反映。単位：ワールド座標単位（mm固定ではない）")
    debris_faces: IntProperty(name='Maximum faces',default=100,min=0,description="旧連結成分除去の最大面数（枚）。大きいほど大きな小片も候補。面積条件が有効なら両方を満たす必要あり。次の判定に反映")
    debris_area: FloatProperty(name='Maximum world area (0 = disabled)',default=0,min=0,description="旧連結成分除去の最大面積（ワールド座標単位の二乗）。増やすと大きな小片も候補。0で面積条件無効。次の判定に反映")
    debris_all: BoolProperty(name='Keep largest component only',default=False,description="最大の連結成分以外をゴミとする")

    language: EnumProperty(name='Language / 言語',items=[('JA','日本語',''),('EN','English','')],default='JA',description="パネルの表示言語")
    hole_margin: FloatProperty(name='Boundary margin (world units)',default=0,min=0,max=500,precision=4,description="対応する作業メッシュの境界から作業メッシュの辺に沿って広げる距離。増やすと連結探索起点が広がる。0で余白なし。境界限定を再実行。単位：ワールド座標単位（mm固定ではない）")

projection_preview={}
def boundary_source_changed(s,c):
    s.guide_boundary_data=''
    s.extraction_rim_ref=None; s.extraction_rim_data=''; s.extraction_filled_target=None
    s.extraction_batch_ref=None; s.extraction_batch_data=''
    s.guide_dirty=True
    clear_projection_preview()
    if c and c.area: c.area.tag_redraw()

def clear_projection_preview():
    h=projection_preview.pop('handle',None)
    projection_preview.clear()
    if h is not None: bpy.types.SpaceView3D.draw_handler_remove(h,'WINDOW')

class MRS_OT_projection_clear(bpy.types.Operator):
    bl_idname='mrs.projection_clear'
    bl_description="境界線のプレビューを解除します。生成済みカーブ、推定面、マスクは削除しません。"
    bl_label='Clear preview / プレビュー解除'
    def execute(self,c):
        clear_projection_preview(); c.area.tag_redraw(); return {'FINISHED'}

def boundary_loops(mesh):
    ids=np.empty(len(mesh.loops),dtype=np.int32)
    mesh.loops.foreach_get('edge_index',ids)
    counts=np.bincount(ids,minlength=len(mesh.edges))
    edges=np.empty(len(mesh.edges)*2,dtype=np.int32)
    mesh.edges.foreach_get('vertices',edges)
    adj={}
    for x,y in edges.reshape(-1,2)[counts==1]:
        x=int(x); y=int(y)
        adj.setdefault(x,[]).append(y); adj.setdefault(y,[]).append(x)
    remaining=set(adj); loops=[]
    while remaining:
        start=remaining.pop(); component={start}; stack=[start]
        while stack:
            for v in adj[stack.pop()]:
                if v in remaining:
                    remaining.remove(v); component.add(v); stack.append(v)
        if len(component)<3 or any(len(adj[v])!=2 for v in component): continue
        loop=[start]; seen={start}; prev=None; cur=start
        while True:
            nxt=next(v for v in adj[cur] if v!=prev)
            if nxt in seen: break
            loop.append(nxt); seen.add(nxt); prev,cur=cur,nxt
        if nxt==start and len(loop)==len(component): loops.append(loop)
    return loops

class MRS_OT_projection_boundary(bpy.types.Operator):
    bl_idname='mrs.projection_boundary'
    bl_description="基準メッシュの閉じた開口境界をすべて検出し、オレンジの線で表示します。Object Modeで実行。元の形状は変更しません。"
    bl_label='Detect boundaries / 穴の境界を検出'
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ref=s.guide_source or s.projection_source
        if not ref or ref.type!='MESH' or ref.mode!='OBJECT' or ref.get('mrs_surface_guide'):
            self.report({'ERROR'},'基準メッシュをオブジェクトモードにしてください'); return {'CANCELLED'}
        if not s.guide_source: s.guide_source=ref
        yield 2,"境界を検出 / Detecting boundaries"
        loops=boundary_loops(ref.data)
        if not loops:
            self.report({'WARNING'},'閉じた境界がありません'); return {'CANCELLED'}
        lines=[]
        for i,loop in enumerate(loops):
            yield 20+65*i/max(1,len(loops)),f"境界 {i+1}/{len(loops)}"
            for x,y in zip(loop,loop[1:]+loop[:1]):
                lines.extend([ref.matrix_world@ref.data.vertices[x].co,ref.matrix_world@ref.data.vertices[y].co])
        yield 95,"境界を表示 / Drawing boundaries"
        clear_projection_preview()
        scene=c.scene
        shader=gpu.shader.from_builtin('UNIFORM_COLOR')
        batch=batch_for_shader(shader,'LINES',{'pos':lines})
        def draw():
            ctx=bpy.context
            if ctx.scene!=scene or not ctx.area or ctx.area.type!='VIEW_3D': return
            try:
                if ctx.scene.mrs.guide_source!=ref: return
                shader.bind(); shader.uniform_float('color',(1,.35,.05,1))
                gpu.state.depth_test_set('LESS_EQUAL')
                try:
                    batch.draw(shader)
                    selected=projection_preview.get('selected_batch')
                    if selected:
                        shader.uniform_float('color',(.15,1.,.45,1.))
                        selected.draw(shader)
                finally: gpu.state.depth_test_set('NONE')
            except (ReferenceError,RuntimeError): pass
        projection_preview['handle']=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_VIEW')
        projection_preview['count']=len(loops)
        projection_preview['ref']=ref
        projection_preview['loops']=loops
        projection_preview['counts']=(len(ref.data.vertices),len(ref.data.edges),len(ref.data.polygons))
        if c.area: c.area.tag_redraw()
        self.report({'INFO'},f'閉じた境界 / Closed boundaries: {len(loops)}')
        return {'FINISHED'}

class MRS_OT_add_seed(bpy.types.Operator):
    bl_idname='mrs.add_seed'
    bl_description="内側・外側判定用の参照球を作成します。"
    bl_label='Add movable reference sphere'
    bl_options={'REGISTER','UNDO'}
    side: EnumProperty(items=[('INNER','Inner',''),('OUTER','Outer','')])
    def execute(self,c):
        if not c.preferences.edit.use_global_undo: return {'CANCELLED'}
        if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
        if self.side=='OUTER':
            existing=next((o for o in c.scene.objects if o.get('mrs_seed_side')=='OUTER'),None)
            if existing:
                for o in c.selected_objects: o.select_set(False)
                existing.select_set(True); c.view_layer.objects.active=existing
                return {'FINISHED'}
        ob=bpy.data.objects.new('MRS '+self.side+' reference',None)
        c.collection.objects.link(ob)
        ob.empty_display_type='SPHERE'; ob.empty_display_size=1
        ob.location=c.scene.cursor.location; ob.show_in_front=True
        ob['mrs_seed_side']=self.side
        for o in c.selected_objects: o.select_set(False)
        ob.select_set(True); c.view_layer.objects.active=ob
        return {'FINISHED'}

class MRS_OT_rim(bpy.types.Operator):
    bl_idname='mrs.capture_rim'
    bl_description="選択した境界を参照情報として登録します。"
    bl_label='Draw rim on sculpt mesh'
    bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        ob=c.scene.mrs.projection_target
        if not ob or ob!=c.object or ob.mode!='SCULPT':
            self.report({'ERROR'},'投影先を選択してスカルプトモードにしてください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo or ob.use_dynamic_topology_sculpting or any(m.show_viewport for m in ob.modifiers):
            self.report({'ERROR'},'Global Undoを有効にし、Dyntopoとモディファイアを無効にしてください'); return {'CANCELLED'}
        self.target=ob; self.area=c.area
        self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d
        self.coords=[ob.matrix_world@v.co for v in ob.data.vertices]
        self.adj=[[] for v in self.coords]
        for edge in ob.data.edges:
            a,b=edge.vertices; w=(self.coords[a]-self.coords[b]).length
            self.adj[a].append((b,w)); self.adj[b].append((a,w))
        self.points=[]; self.undo=[]; self.redo=[]; self.paths=[]; self.cache={}
        self.h1=bpy.types.SpaceView3D.draw_handler_add(self.draw3,(),'WINDOW','POST_VIEW')
        self.h2=bpy.types.SpaceView3D.draw_handler_add(self.draw2,(),'WINDOW','POST_PIXEL')
        self.area.header_text_set('Rim: click / Ctrl+Z / Enter / Esc')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def path(self,a,b):
        import heapq
        if (a,b) in self.cache: return self.cache[a,b]
        goal=self.coords[b]; dist={a:0.}; prev={}; queue=[((self.coords[a]-goal).length,0.,a)]
        while queue:
            _,g,i=heapq.heappop(queue)
            if g!=dist[i]: continue
            if i==b:
                path=[b]
                while path[-1]!=a: path.append(prev[path[-1]])
                path.reverse(); self.cache[a,b]=path; self.cache[b,a]=path[::-1]; return path
            for j,w in self.adj[i]:
                ng=g+w
                if ng<dist.get(j,float('inf')):
                    dist[j]=ng; prev[j]=i
                    heapq.heappush(queue,(ng+(self.coords[j]-goal).length,ng,j))
        return []
    def refresh(self):
        p=self.points
        self.paths=[self.path(a,b) for a,b in zip(p,p[1:]+(p[:1] if len(p)>2 else []))]
        self.area.tag_redraw()
    def draw3(self):
        if bpy.context.area!=self.area or not self.points: return
        sh=gpu.shader.from_builtin('UNIFORM_COLOR'); sh.bind()
        sh.uniform_float('color',(1,.65,.1,1)); gpu.state.point_size_set(9)
        try:
            batch_for_shader(sh,'POINTS',{'pos':[self.coords[i] for i in self.points]}).draw(sh)
            for path in self.paths:
                if len(path)>1: batch_for_shader(sh,'LINE_STRIP',{'pos':[self.coords[i] for i in path]}).draw(sh)
        finally: gpu.state.point_size_set(1)
    def draw2(self):
        import blf
        if bpy.context.area!=self.area: return
        for n,i in enumerate(self.points):
            q=vu.location_3d_to_region_2d(self.region,self.rv,self.coords[i])
            if q is not None:
                blf.position(0,q.x+8,q.y+8,0); blf.size(0,14); blf.draw(0,str(n+1))
    def finish(self):
        bpy.types.SpaceView3D.draw_handler_remove(self.h1,'WINDOW')
        bpy.types.SpaceView3D.draw_handler_remove(self.h2,'WINDOW')
        self.area.header_text_set(None); self.area.tag_redraw()
    def modal(self,c,e):
        if e.value!='PRESS': return {'PASS_THROUGH'}
        if e.type=='ESC' or c.object!=self.target or self.target.mode!='SCULPT':
            self.finish(); return {'CANCELLED'}
        if e.ctrl and e.type=='Z':
            src,dst=(self.redo,self.undo) if e.shift else (self.undo,self.redo)
            if src: dst.append(list(self.points)); self.points=src.pop()
        elif e.type in {'RET','NUMPAD_ENTER'}:
            if len(self.points)<3 or not all(self.paths):
                self.report({'WARNING'},'3点以上の接続可能な点を指定してください'); return {'RUNNING_MODAL'}
            edges=[tuple(sorted((a,b))) for path in self.paths for a,b in zip(path,path[1:])]
            degree={}
            for a,b in edges: degree[a]=degree.get(a,0)+1; degree[b]=degree.get(b,0)+1
            if len(set(edges))!=len(edges) or any(v!=2 for v in degree.values()):
                self.report({'WARNING'},'縁が交差または重複しています'); return {'RUNNING_MODAL'}
            old={tuple(e) for e in json.loads(self.target.get('mrs_rim_edges','[]'))}
            self.target['mrs_rim_edges']=json.dumps(sorted(old|set(edges)))
            if 'mrs_side_counts' in self.target: del self.target['mrs_side_counts']
            self.finish(); return {'FINISHED'}
        elif e.type=='BACK_SPACE':
            if self.points: self.undo.append(list(self.points)); self.redo.clear(); self.points.pop()
        elif e.type=='LEFTMOUSE':
            x=e.mouse_x-self.region.x; y=e.mouse_y-self.region.y
            if not (0<=x<self.region.width and 0<=y<self.region.height): return {'PASS_THROUGH'}
            for i,v in enumerate(self.points):
                q=vu.location_3d_to_region_2d(self.region,self.rv,self.coords[v])
                if q is not None and (q-Vector((x,y))).length<14:
                    self.undo.append(list(self.points)); self.redo.clear(); self.points.pop(i); self.refresh(); return {'RUNNING_MODAL'}
            origin=vu.region_2d_to_origin_3d(self.region,self.rv,(x,y)); direction=vu.region_2d_to_vector_3d(self.region,self.rv,(x,y))
            inv=self.target.matrix_world.inverted()
            hit,loc,_,fi=self.target.ray_cast(inv@origin,(inv.to_3x3()@direction).normalized())
            if hit and 0<=fi<len(self.target.data.polygons):
                v=min(self.target.data.polygons[fi].vertices,key=lambda i:(self.target.data.vertices[i].co-loc).length_squared)
                if v not in self.points: self.undo.append(list(self.points)); self.redo.clear(); self.points.append(v)
        else: return {'PASS_THROUGH'}
        self.refresh(); return {'RUNNING_MODAL'}

class MRS_OT_clear_rim(bpy.types.Operator):
    bl_idname='mrs.clear_rim'
    bl_description="登録した境界情報を解除します。"
    bl_label='Clear registered rims'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob or not c.preferences.edit.use_global_undo: return {'CANCELLED'}
        for k in ('mrs_rim_edges','mrs_side_counts'):
            if k in ob: del ob[k]
        return {'FINISHED'}

class MRS_OT_classify(bpy.types.Operator):
    bl_idname='mrs.classify_sides'
    bl_description="参照情報からメッシュの内側・外側を分類します。"
    bl_label='Classify inner and outer faces'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob or ob.mode!='OBJECT':
            self.report({'ERROR'},'投影先をオブジェクトモードにしてください'); return {'CANCELLED'}
        try:
            rim={tuple(e) for e in json.loads(ob.get('mrs_rim_edges','[]'))}
            if not rim: raise ValueError('投影先の縁を先に指定してください')
            mesh=ob.data; pts=[ob.matrix_world@v.co for v in mesh.vertices]
            polys=[tuple(f.vertices) for f in mesh.polygons]
            tree=BVHTree.FromPolygons(pts,polys)
            edges={}; adj=[[] for f in polys]
            for i,f in enumerate(polys):
                for x,y in zip(f,f[1:]+f[:1]):
                    k=tuple(sorted((x,y)))
                    if k not in rim: edges.setdefault(k,[]).append(i)
            for fs in edges.values():
                if len(fs)==2: a,b=fs; adj[a].append(b); adj[b].append(a)
            labels=np.zeros(len(polys),dtype=np.int32)
            for side,val in [('INNER',1),('OUTER',2)]:
                for o in c.scene.objects:
                    if o.get('mrs_seed_side')!=side: continue
                    _,_,i,_=tree.find_nearest(o.matrix_world.translation)
                    if i is None: continue
                    if labels[i] and labels[i]!=val: raise ValueError('内外が接続しています。縁を追加してください')
                    if labels[i]==val: continue
                    labels[i]=val; stack=[i]
                    while stack:
                        for j in adj[stack.pop()]:
                            if labels[j] and labels[j]!=val: raise ValueError('内外が接続しています。縁を追加してください')
                            if not labels[j]: labels[j]=val; stack.append(j)
            if not np.any(labels==1) or not np.any(labels==2): raise ValueError('内外両方の基準球が必要です')
            attr=mesh.attributes.get('mrs_side') or mesh.attributes.new('mrs_side','INT','FACE')
            attr.data.foreach_set('value',labels); mesh.update()
            ob['mrs_side_counts']=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)]
            self.report({'INFO'},'内外分類を保存しました'); return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

def clip_attribute(mesh,name,domain,values):
    attr=mesh.attributes.get(name)
    if not attr: attr=mesh.attributes.new(name,'BOOLEAN',domain)
    attr.data.foreach_set('value',np.asarray(values,dtype=bool))

def clip_read(mesh,name,n):
    a=np.zeros(n,dtype=bool); attr=mesh.attributes.get(name)
    if attr: attr.data.foreach_get('value',a)
    return a

def clip_restore(ob):
    mesh=ob.data
    for domain,name,n in [('POINT','.hide_vert',len(mesh.vertices)),('FACE','.hide_poly',len(mesh.polygons))]:
        backup=mesh.attributes.get('mrs_backup'+name)
        if backup:
            clip_attribute(mesh,name,domain,clip_read(mesh,'mrs_backup'+name,n))
            mesh.attributes.remove(backup)
    ob['mrs_clip_on']=False

_mask_sessions={}
_mask_draw=None
def mask_session(ob):
    key=ob.as_pointer()
    session=_mask_sessions.get(key)
    if session and session['mesh']==ob.data.as_pointer() and len(session['values'])==len(ob.data.vertices): return session
    coords=np.empty(len(ob.data.vertices)*3,dtype=np.float32); ob.data.vertices.foreach_get('co',coords); coords=coords.reshape(-1,3)
    allowed=clip_read(ob.data,'mrs_clip_allowed',len(coords))
    tree=KDTree(len(coords))
    for i,p in enumerate(coords): tree.insert(Vector(p),i)
    tree.balance()
    ob.data.calc_loop_triangles()
    tri=np.empty(len(ob.data.loop_triangles)*3,dtype=np.int32); ob.data.loop_triangles.foreach_get('vertices',tri); tri=tri.reshape(-1,3)
    values=np.zeros(len(coords),dtype=np.float32)
    session=dict(mesh=ob.data.as_pointer(),coords=coords,allowed=allowed,tree=tree,tri=tri,values=values,history=[],redo=[],dirty=True,region_batch=None,mask_batch=None)
    _mask_sessions[key]=session
    return session

def mask_draw():
    c=bpy.context
    if not c.scene or not hasattr(c.scene,'mrs'): return
    s=c.scene.mrs; ob=s.projection_target
    if not ob or not ob.visible_get(): return
    d=_mask_sessions.get(ob.as_pointer())
    if not d or d['mesh']!=ob.data.as_pointer() or len(d['values'])!=len(ob.data.vertices): return
    sh=gpu.shader.from_builtin('UNIFORM_COLOR')
    if d['region_batch'] is None:
        t=d['tri'][np.all(d['allowed'][d['tri']],axis=1)]
        if len(t): d['region_batch']=batch_for_shader(sh,'TRIS',{'pos':d['coords']},indices=t)
    if d['dirty']:
        t=d['tri'][np.all(d['values'][d['tri']]>=.5,axis=1)]
        d['mask_batch']=batch_for_shader(sh,'TRIS',{'pos':d['coords']},indices=t) if len(t) else None
        d['dirty']=False
    gpu.state.blend_set('ALPHA'); gpu.state.depth_test_set('LESS_EQUAL')
    gpu.matrix.push()
    try:
        gpu.matrix.multiply_matrix(ob.matrix_world); sh.bind()
        if s.show_mask_region and ob.data.attributes.get('mrs_clip_allowed') and d['region_batch']:
            sh.uniform_float('color',(1,.35,.03,.35)); d['region_batch'].draw(sh)
        if d['mask_batch']:
            sh.uniform_float('color',(.015,.015,.015,.85)); d['mask_batch'].draw(sh)
    finally:
        gpu.matrix.pop(); gpu.state.blend_set('NONE'); gpu.state.depth_test_set('NONE')

def boundary_curve_owned(ob):
    return bool(ob and ob.type=='CURVE' and ob.get('mrs_common_boundary_curve')==1)

def boundary_curve_color_get(s):
    ob=s.boundary_curve_object
    if boundary_curve_owned(ob): return tuple(ob.color[:3])
    return tuple(s.get('mrs_boundary_color',(1.,.35,.05)))

def boundary_curve_material(ob,rgb):
    if not boundary_curve_owned(ob): raise ValueError('専用の境界線カーブを指定してください')
    rgba=tuple(float(v) for v in rgb[:3])+(1.,)
    if ob.data.users>1: ob.data=ob.data.copy()
    data=ob.data
    index=next((i for i,m in enumerate(data.materials) if m and m.get('mrs_boundary_material')==1),None)
    mat=data.materials[index] if index is not None else None
    if not mat or mat.users>1:
        mat=bpy.data.materials.new('MRS Boundary Line')
        mat['mrs_boundary_material']=1
        if index is None:
            data.materials.append(mat); index=len(data.materials)-1
        else: data.materials[index]=mat
    ob.color=rgba
    mat.diffuse_color=rgba
    mat.use_nodes=True
    nodes=mat.node_tree.nodes; links=mat.node_tree.links
    bsdf=next((n for n in nodes if n.type=='BSDF_PRINCIPLED'),None)
    if bsdf is None: bsdf=nodes.new('ShaderNodeBsdfPrincipled')
    output=next((n for n in nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output),None)
    if output is None: output=nodes.new('ShaderNodeOutputMaterial')
    for name in ('Base Color','Emission Color','Emission Strength'):
        socket=bsdf.inputs.get(name)
        if socket:
            for link in list(socket.links): links.remove(link)
    bsdf.inputs['Base Color'].default_value=rgba
    bsdf.inputs['Roughness'].default_value=.65
    if bsdf.inputs.get('Emission Color'): bsdf.inputs['Emission Color'].default_value=rgba
    if bsdf.inputs.get('Emission Strength'): bsdf.inputs['Emission Strength'].default_value=.35
    if not any(link.from_node==bsdf for link in output.inputs['Surface'].links):
        for link in list(output.inputs['Surface'].links): links.remove(link)
        links.new(bsdf.outputs['BSDF'],output.inputs['Surface'])
    for spline in data.splines: spline.material_index=index
    data.update_tag(); ob.update_tag()
    return mat

def boundary_curve_color_set(s,value):
    rgb=tuple(float(v) for v in value)
    s['mrs_boundary_color']=list(rgb)
    ob=s.boundary_curve_object
    if boundary_curve_owned(ob): boundary_curve_material(ob,rgb)

def boundary_curve_remove(ob):
    if not boundary_curve_owned(ob): return
    data=ob.data
    mats={m for m in data.materials if m and m.get('mrs_boundary_material')==1}
    bpy.data.objects.remove(ob,do_unlink=True)
    if not data.users: bpy.data.curves.remove(data)
    for mat in mats:
        if not mat.users: bpy.data.materials.remove(mat)

class MRS_OT_boundary_curve_material(bpy.types.Operator):
    bl_idname='mrs.boundary_curve_material'
    bl_label='Apply boundary material / マテリアルを適用・修復'
    bl_description='既存カーブの色を専用マテリアルのベースカラーとビューポート色に反映する。再生成不要'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; ob=s.boundary_curve_object
        if not boundary_curve_owned(ob):
            self.report({'ERROR'},'先に境界線カーブを生成してください'); return {'CANCELLED'}
        try:
            boundary_curve_color_set(s,tuple(ob.color[:3]))
            if c.area: c.area.tag_redraw()
            self.report({'INFO'},'境界線マテリアルを適用しました')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_boundary_curve_solid_color(bpy.types.Operator):
    bl_idname='mrs.boundary_curve_solid_color'
    bl_label='Show material colors / ソリッドでマテリアル色を表示'
    bl_description='この3Dビューのソリッド表示のカラータイプをマテリアルに変更する。他のオブジェクトの表示色にも影響する'
    bl_options={'INTERNAL'}
    def execute(self,c):
        if not c.area or c.area.type!='VIEW_3D': return {'CANCELLED'}
        c.space_data.shading.color_type='MATERIAL'
        c.area.tag_redraw()
        return {'FINISHED'}

class MRS_OT_boundary_curve(bpy.types.Operator):
    bl_idname='mrs.boundary_curve'
    bl_description="全穴または登録した1穴を実測座標に沿う閉じたPOLYカーブとして生成します。前回の専用カーブを置き換えます。"
    bl_label='Create boundary curve / 境界線カーブを作成'
    bl_options={'REGISTER','UNDO'}
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ref=s.guide_source or s.projection_source
        if not ref or ref.type!='MESH' or ref.mode!='OBJECT' or ref.get('mrs_surface_guide'):
            self.report({'ERROR'},'基準メッシュをObject Modeにしてください'); return {'CANCELLED'}
        curve=None; ob=None
        try:
            yield 2,"境界を検出 / Detecting boundaries"
            if not s.guide_source: s.guide_source=ref
            if s.boundary_curve_scope=='ONE':
                _,closed,pts=boundary_read_selected(ref,s.guide_boundary_data,require_winding=False)
                if not closed: raise ValueError('閉じた穴を選択してください')
                paths=[pts]
            else:
                paths=[[ref.matrix_world@ref.data.vertices[i].co for i in loop] for loop in boundary_loops(ref.data)]
            if not paths: raise ValueError('閉じた境界がありません')
            yield 25,"カーブを生成 / Creating curves"
            curve=bpy.data.curves.new('MRS Boundary Curves','CURVE')
            curve.dimensions='3D'; curve.bevel_depth=s.boundary_width; curve.bevel_resolution=1
            for i,path in enumerate(paths):
                yield 25+65*i/max(1,len(paths)),f"カーブ {i+1}/{len(paths)}"
                spline=curve.splines.new('POLY'); spline.points.add(len(path)-1)
                for p,co in zip(spline.points,path): p.co=(*tuple(co),1)
                spline.use_cyclic_u=True
            ob=bpy.data.objects.new('MRS Boundary Curves',curve); c.collection.objects.link(ob)
            ob.show_in_front=True; ob.hide_render=True
            ob['mrs_boundary_display']=True; ob['mrs_common_boundary_curve']=1
            rgb=boundary_curve_color_get(s)
            boundary_curve_material(ob,rgb)
            s['mrs_boundary_color']=list(rgb)
            old=s.boundary_curve_object; s.boundary_curve_object=ob
            boundary_curve_remove(old)
            self.report({'INFO'},f'境界線カーブ: {len(paths)} 本')
            return {'FINISHED'}
        except (Exception,GeneratorExit) as ex:
            if ob and s.boundary_curve_object!=ob:
                if boundary_curve_owned(ob):
                    boundary_curve_remove(ob); curve=None
                else: bpy.data.objects.remove(ob,do_unlink=True)
            if curve and not curve.users: bpy.data.curves.remove(curve)
            if isinstance(ex,GeneratorExit): raise
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_boundary_curve_manage(bpy.types.Operator):
    bl_idname='mrs.boundary_curve_manage'
    bl_description="境界線カーブだけを表示・非表示・削除します。元メッシュは変更しません。"
    bl_label='Manage boundary curve / 境界線カーブの管理'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[('SHOW','Show',''),('HIDE','Hide',''),('DELETE','Delete','')])
    def execute(self,c):
        s=c.scene.mrs; ob=s.boundary_curve_object
        if not boundary_curve_owned(ob): return {'CANCELLED'}
        if self.action=='DELETE':
            s.boundary_curve_object=None; boundary_curve_remove(ob)
        elif c.view_layer.objects.get(ob.name):
            if self.action=='SHOW':
                try: boundary_curve_color_set(s,tuple(ob.color[:3]))
                except Exception as ex:
                    self.report({'ERROR'},str(ex)); return {'CANCELLED'}
            ob.hide_set(self.action=='HIDE')
        else: return {'CANCELLED'}
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

class MRS_OT_base_mask(bpy.types.Operator):
    bl_idname='mrs.base_mask'
    bl_description="基準メッシュからマスクを作成します。"
    bl_label='Reference mesh mask preparation'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[(k,k,'') for k in ('SELECT','MASK','GROW','SHRINK')])
    def execute(self,c):
        ref=c.scene.mrs.projection_source
        if not ref or ref.type!='MESH' or ref.data.users>1: return {'CANCELLED'}
        try:
            if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
            for ob in c.selected_objects: ob.select_set(False)
            ref.select_set(True); c.view_layer.objects.active=ref
            mesh=ref.data
            if self.action=='SELECT':
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.select_mode(type='EDGE')
                bpy.ops.mesh.select_all(action='DESELECT')
                bpy.ops.mesh.select_non_manifold(extend=False,use_wire=False,use_boundary=True,use_multi_face=False,use_non_contiguous=False,use_verts=False)
                return {'FINISHED'}
            n=len(mesh.vertices)
            if self.action=='MASK':
                values=np.zeros(n,dtype=np.float32); selected=np.empty(n,dtype=bool); mesh.vertices.foreach_get('select',selected)
                if not selected.any(): raise ValueError('境界辺を選択してください')
                values[selected]=1
                clip_attribute(mesh,'mrs_base_boundary','POINT',selected)
            else:
                mask=mesh.attributes.get('.sculpt_mask')
                if not mask: raise ValueError('先にマスクを作成してください')
                values=np.empty(n,dtype=np.float32); mask.data.foreach_get('value',values)
                edges=np.empty(len(mesh.edges)*2,dtype=np.int32); mesh.edges.foreach_get('vertices',edges); edges=edges.reshape(-1,2)
                for _ in range(c.scene.mrs.base_mask_steps):
                    old=values.copy()
                    op=np.maximum if self.action=='GROW' else np.minimum
                    op.at(values,edges[:,0],old[edges[:,1]]); op.at(values,edges[:,1],old[edges[:,0]])
            mask=mesh.attributes.get('.sculpt_mask') or mesh.attributes.new('.sculpt_mask','FLOAT','POINT')
            mask.data.foreach_set('value',values); mesh.update()
            bpy.ops.object.mode_set(mode='SCULPT')
            self.report({'INFO'},f'マスク頂点: {int(np.count_nonzero(values>=.5))}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_clip(bpy.types.Operator):
    bl_idname='mrs.clip'
    bl_description="指定した範囲でクリッピングを行います。"
    bl_label='3D clipping region'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[(k,k,'') for k in ('BUILD','ON','OFF','CLEAR','APPLY')])
    def execute(self,c):
        s=c.scene.mrs; ob=s.projection_target; ref=s.projection_source
        if not ob or ob.type!='MESH' or ob!=c.object or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'作業メッシュをアクティブにし、Dyntopoを解除してください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo: return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; mesh=ob.data
        try:
            if self.action=='BUILD':
                if not ref or ref==ob or ref.mode!='OBJECT': raise ValueError('基準メッシュのマスク作成後、作業メッシュを選択してください')
                base_mask=ref.data.attributes.get('.sculpt_mask')
                if not base_mask: raise ValueError('先に基準メッシュのマスクを作成してください')
                mv=np.empty(len(ref.data.vertices),dtype=np.float32); base_mask.data.foreach_get('value',mv)
                if not np.any(mv>=.5): raise ValueError('基準メッシュのマスクが空です')
                loops=boundary_loops(ref.data)
                if not loops: raise ValueError('閉じた穴の境界がありません')
                def coords(o):
                    a=np.empty(len(o.data.vertices)*3,dtype=np.float32); o.data.vertices.foreach_get('co',a)
                    m=np.asarray(o.matrix_world); return a.reshape(-1,3)@m[:3,:3].T+m[:3,3]
                rp=coords(ref); tp=coords(ob); allowed=np.zeros(len(tp),dtype=bool)
                margin=s.projection_margin_world
                for loop in loops:
                    if not np.any(mv[loop]>=.5): continue
                    ring=rp[loop]; origin=ring.mean(0)
                    _,_,axes=np.linalg.svd(ring-origin,full_matrices=False)
                    if len(axes)<3: continue
                    poly=((ring-origin)@axes.T)[:,:2]
                    q=(tp-origin)@axes.T
                    ids=np.flatnonzero(np.all(q[:,:2]>=poly.min(0)-abs(margin),axis=1)&np.all(q[:,:2]<=poly.max(0)+abs(margin),axis=1))
                    if not len(ids): continue
                    # Rasterize the filled virtual patch once; lookup is O(vertices).
                    lo=poly.min(0)-abs(margin); hi=poly.max(0)+abs(margin)
                    step=max(float(np.max(hi-lo))/1024,1e-9)
                    w,h=np.maximum(1,np.ceil((hi-lo)/step).astype(int)+2)
                    grid=np.zeros((h,w),dtype=bool)
                    pp=(poly-lo)/step
                    for row in range(h):
                        yy=row+.5; cuts=[]
                        for a,b in zip(pp,np.roll(pp,-1,axis=0)):
                            if (a[1]>yy)!=(b[1]>yy):
                                cuts.append(a[0]+(yy-a[1])*(b[0]-a[0])/(b[1]-a[1]))
                        cuts.sort()
                        for left,right in zip(cuts[::2],cuts[1::2]):
                            grid[row,max(0,int(np.ceil(left-.5))):min(w,int(np.ceil(right-.5)))]=True
                    if margin:
                        radius=min(1024,int(np.ceil(abs(margin)/step)))
                        # Separable square dilation/erosion, approximate world margin.
                        for axis in (0,1):
                            g=grid if axis==0 else grid.T
                            pad=np.pad(g,((radius,radius),(0,0)),constant_values=False)
                            cs=np.vstack([np.zeros((1,pad.shape[1]),dtype=np.int32),np.cumsum(pad,axis=0,dtype=np.int32)])
                            count=cs[2*radius+1:]-cs[:-(2*radius+1)]
                            g=count>0 if margin>0 else count==2*radius+1
                            grid=g if axis==0 else g.T
                    pix=np.floor((q[ids,:2]-lo)/step).astype(int)
                    inside=grid[np.clip(pix[:,1],0,h-1),np.clip(pix[:,0],0,w-1)]
                    ids=ids[inside]
                    if not len(ids): continue

                    allowed[ids]=True
                # Include the actual painted base surface, independently of hole interiors.
                painted=np.flatnonzero(mv>=.5)
                if len(painted):
                    tree=KDTree(len(rp))
                    for i,v in enumerate(rp): tree.insert(Vector(v),i)
                    tree.balance()
                    for i,v in enumerate(tp):
                        if not allowed[i]:
                            _,j,_=tree.find(Vector(v))
                            allowed[i]=mv[j]>=.5
                if not allowed.any(): raise ValueError('クリッピング範囲が空です')
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            if mesh.attributes.get('mrs_backup.hide_vert') or mesh.attributes.get('mrs_backup.hide_poly'):
                clip_restore(ob)
            if self.action=='BUILD':
                clip_attribute(mesh,'mrs_clip_allowed','POINT',allowed)
                ob['mrs_clip_on']=True
                _mask_sessions.pop(ob.as_pointer(),None)
                mask_session(ob)
                self.report({'INFO'},f'許容頂点: {int(allowed.sum())} / {len(allowed)}')
            elif self.action=='CLEAR':
                attr=mesh.attributes.get('mrs_clip_allowed')
                if attr: mesh.attributes.remove(attr)
                ob['mrs_clip_on']=False
                _mask_sessions.pop(ob.as_pointer(),None)
            elif self.action=='ON':
                if not mesh.attributes.get('mrs_clip_allowed'): raise ValueError('先に領域を生成してください')
                ob['mrs_clip_on']=True
            elif self.action=='OFF':
                ob['mrs_clip_on']=False
            elif self.action=='APPLY':
                if not mesh.attributes.get('mrs_clip_allowed'): raise ValueError('先に領域を生成してください')
                mask=mesh.attributes.get('.sculpt_mask')
                if mask:
                    values=np.empty(len(mask.data),dtype=np.float32); mask.data.foreach_get('value',values)
                    values[~clip_read(mesh,'mrs_clip_allowed',len(values))]=0
                    mask.data.foreach_set('value',values)
            mesh.update(); ob.update_tag()
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

class MRS_OT_clear_mask(bpy.types.Operator):
    bl_idname='mrs.clear_mask'
    bl_description="対象のスカルプトマスクを全解除します。頂点座標は変更しません。"
    bl_label='Clear all masks / マスク全解除'
    bl_options={'REGISTER','UNDO'}
    use_target: BoolProperty(default=False)
    def execute(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
        ob=c.scene.mrs.projection_target if self.use_target else c.object
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'}:
            self.report({'ERROR'},'解除するメッシュを選択してください'); return {'CANCELLED'}
        if ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'共有メッシュまたはDyntopoは非対応です'); return {'CANCELLED'}
        d=_mask_sessions.get(ob.as_pointer())
        if d:
            ids=np.flatnonzero(d['values']); d['history'].append((ids,d['values'][ids].copy(),np.zeros(len(ids),dtype=np.float32))); d['redo'].clear(); d['values'].fill(0); d['dirty']=True
            if c.area: c.area.tag_redraw()
            return {'FINISHED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt:
                if c.object!=ob: raise ValueError('対象をアクティブにしてください')
                bpy.ops.object.mode_set(mode='OBJECT')
            mask=ob.data.attributes.get('.sculpt_mask')
            if mask:
                if mask.domain!='POINT' or mask.data_type!='FLOAT': raise ValueError('Invalid mask attribute')
                mask.data.foreach_set('value',np.zeros(len(mask.data),dtype=np.float32))
            ob.data.update(); ob.update_tag()
            if 'mrs_debris_preview' in ob: del ob['mrs_debris_preview']
            c.view_layer.update()
            self.report({'INFO'},f'{ob.name}: マスク全解除')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT' and c.object==ob: bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

class MRS_OT_overlap_mask(bpy.types.Operator):
    bl_idname='mrs.overlap_mask'
    bl_description="基準メッシュで選択した面に近い作業メッシュの頂点をマスクします。投影許容距離を使います。"
    bl_label='Protect overlapping surface'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; ref=s.projection_source; ob=s.projection_target
        if not ref or not ob or ref==ob or ref.type!='MESH' or ob.type!='MESH' or c.object!=ob or ref.mode!='OBJECT' or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'別々のメッシュを指定し、作業メッシュをアクティブにしてください。Dyntopoは解除してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            ref.data.calc_loop_triangles()
            if not len(ref.data.loop_triangles): raise ValueError('基準メッシュに面がありません')
            verts=[ref.matrix_world@v.co for v in ref.data.vertices]
            tris=[tuple(t.vertices) for t in ref.data.loop_triangles]
            tree=BVHTree.FromPolygons(verts,tris,all_triangles=True)
            values=np.zeros(len(ob.data.vertices),dtype=np.float32)
            tol=s.overlap_distance
            for v in ob.data.vertices:
                hit,normal,index,distance=tree.find_nearest(ob.matrix_world@v.co,tol)
                if hit is not None and distance<=tol: values[v.index]=1
            mesh=ob.data
            for name in ('mrs_distance_allowed','mrs_hole_input'):
                attr=mesh.attributes.get(name)
                if attr: mesh.attributes.remove(attr)
            ob['mrs_hole_mode']=False
            if mesh.attributes.get('mrs_backup.hide_vert') or mesh.attributes.get('mrs_backup.hide_poly'): clip_restore(ob)
            _mask_sessions.pop(ob.as_pointer(),None)
            ob['mrs_clip_on']=False
            attr=mesh.attributes.get('mrs_clip_allowed')
            if attr: mesh.attributes.remove(attr)
            mask=mesh.attributes.get('.sculpt_mask')
            if mask is None: mask=mesh.attributes.new('.sculpt_mask','FLOAT','POINT')
            mask.data.foreach_set('value',values); mesh.update(); ob.update_tag()
            self.report({'INFO'},f'保護頂点: {int(values.sum())} / {len(values)}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()


class MRS_OT_select_reference(bpy.types.Operator):
    bl_idname='mrs.select_reference'
    bl_description="基準メッシュの全頂点・辺・面を選択します。形状は変えません。"
    bl_label='Select entire reference mesh'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        ref=c.scene.mrs.projection_source
        if not ref or ref.type!='MESH' or ref.mode!='OBJECT':
            self.report({'ERROR'},'参照メッシュを指定してください'); return {'CANCELLED'}
        for seq in (ref.data.vertices,ref.data.edges,ref.data.polygons):
            seq.foreach_set('select',np.ones(len(seq),dtype=bool))
        ref.data.update()
        self.report({'INFO'},f'参照メッシュ全選択: {len(ref.data.polygons)} faces')
        return {'FINISHED'}

class MRS_OT_hole_limit(bpy.types.Operator):
    bl_idname='mrs.hole_limit'
    bl_description="基準メッシュの全閉境界に対応する作業メッシュ面を探し、そこにつながるマスクだけを残します。Escで中断できます。"
    bl_label='Limit mask using reference hole boundaries'
    bl_options={'REGISTER','UNDO'}
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    _finish=mrs_progress_finish
    def _process(self,c):
        import bmesh
        s=c.scene.mrs; ref=s.projection_source; ob=s.projection_target
        if not ref or not ob or ref==ob or ref.type!='MESH' or ob.type!='MESH' or c.object!=ob or ref.mode!='OBJECT' or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'別々の参照・作業メッシュを指定しDyntopoを解除してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data
            mask=mesh.attributes.get('.sculpt_mask')
            if not mask: raise ValueError('先に投影マスクを生成し反転してください')
            yield 2,'境界を取得中 / Detecting boundaries'
            loops=boundary_loops(ref.data)
            if not loops: raise ValueError('閉じた境界がありません')
            n=len(mesh.vertices)
            if not n: raise ValueError('作業メッシュに頂点がありません')
            original=np.empty(n,dtype=np.float32)
            saved=mesh.attributes.get('mrs_hole_input')
            (saved if saved else mask).data.foreach_get('value',original)
            yield 5,'頂点座標を取得中 / Reading vertices'
            coords=np.array([tuple(ob.matrix_world@v.co) for v in mesh.vertices],dtype=np.float64)
            edges=np.empty(len(mesh.edges)*2,dtype=np.int32); mesh.edges.foreach_get('vertices',edges); edges=edges.reshape(-1,2)
            mesh.calc_loop_triangles()
            tris=[tuple(t.vertices) for t in mesh.loop_triangles]
            if not tris: raise ValueError('作業メッシュに面がありません')
            yield 10,'BVH構築中 / Building BVH'
            tree=BVHTree.FromPolygons([Vector(p) for p in coords],tris,all_triangles=True)
            import heapq
            from collections import deque
            yield 15,'接続情報を構築中 / Building adjacency'
            adj=[[] for _ in range(n)]
            for ei,(x,y) in enumerate(edges):
                x=int(x); y=int(y); adj[x].append(y); adj[y].append(x)
                if ei%50000==0: yield 15,'接続情報を構築中 / Building adjacency'
            rim_seeds=set(); matched=0
            for li,loop in enumerate(loops):
                found=False
                for pi,k in enumerate(loop):
                    if pi%500==0: yield 20+30*li/max(len(loops),1),f'境界 {li+1}/{len(loops)}: 対応面 {pi}/{len(loop)}'
                    pt=ref.matrix_world@ref.data.vertices[k].co
                    hit,normal,index,dist=tree.find_nearest(pt,s.hole_match)
                    if hit is None: continue
                    if s.hole_limit_depth and dist>s.hole_depth: continue
                    rim_seeds.update(tris[index]); found=True
                matched+=int(found)
            if not rim_seeds: raise ValueError('対応する境界面がありません。元のマスクを保持します')
            # Expand only the matched surface, never reconstruct a polygon.
            distances={v:0. for v in rim_seeds}
            heap=[(0.,v) for v in rim_seeds]; heapq.heapify(heap)
            margin=s.hole_margin if s.hole_limit_margin else 0.
            count=0
            while heap:
                d,v=heapq.heappop(heap)
                if d!=distances[v]: continue
                count+=1
                if count%10000==0: yield 55,f'境界余白 / Margin: {count}'
                for w in adj[v]:
                    nd=d+float(np.linalg.norm(coords[w]-coords[v]))
                    if nd<=margin and nd<distances.get(w,float('inf')):
                        distances[w]=nd; heapq.heappush(heap,(nd,w))
            result=np.zeros(n,dtype=bool)
            seeds=list(distances); result[seeds]=True
            # Keep only existing masked components touching the matched rim.
            existing=original>=.5
            queue=deque(seeds); count=0
            while queue:
                v=queue.popleft(); count+=1
                if count%10000==0: yield 75,f'既存マスクの連結探索 / Connected mask: {count}'
                for w in adj[v]:
                    if existing[w] and not result[w]:
                        result[w]=True; queue.append(w)
            if matched<len(loops):
                self.report({'WARNING'},f'対応境界 {matched}/{len(loops)}。未対応境界あり')
            if not result.any(): raise ValueError('対応面がありません。境界対応距離・余白・奥行きを調整してください')
            yield 98,'マスクを反映中 / Applying mask'
            if not saved:
                saved=mesh.attributes.new('mrs_hole_input','FLOAT','POINT'); saved.data.foreach_set('value',original)
            mask.data.foreach_set('value',result.astype(np.float32))
            ob['mrs_hole_mode']=True
            attr=mesh.attributes.get('mrs_distance_allowed')
            if attr: mesh.attributes.remove(attr)
            mesh.update(); ob.update_tag()
            self.report({'INFO'},f'対応境界 {matched}/{len(loops)} / マスク頂点 {int(result.sum())}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

class MRS_OT_purge_overlap(bpy.types.Operator):
    bl_idname='mrs.purge_overlap'
    bl_description="基準メッシュの既存実測面に対応する作業メッシュの頂点を保護マスクから除外します。距離上限なし。境界保護と法線保護を参照します。再実行はマスクを作り直します。"
    bl_label='Exclude mask over existing surface'
    bl_options={'REGISTER','UNDO'}
    cleanup: BoolProperty(default=False)
    def execute(self,c):
        if self.cleanup:
            s=c.scene.mrs; ob=s.cleanup_target; ref=s.cleanup_source
            if not c.preferences.edit.use_global_undo:
                self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
            if not ob or not ref or ob==ref or ob.type!='MESH' or ref.type!='MESH' or ob.data.users>1:
                self.report({'ERROR'},'別々の基準・作業メッシュを指定してください'); return {'CANCELLED'}
            if c.mode not in {'OBJECT','SCULPT'}:
                self.report({'ERROR'},'編集モードを終了してください'); return {'CANCELLED'}
            if c.object!=ob or not ob.visible_get():
                if bpy.ops.mrs.cleanup_activate()!={'FINISHED'}: return {'CANCELLED'}
        return MRS_OT_hole_limit.execute(self,c)
    modal=MRS_OT_hole_limit.modal
    _finish=MRS_OT_hole_limit._finish
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ref=s.cleanup_source if self.cleanup else s.projection_source; ob=s.cleanup_target if self.cleanup else s.projection_target
        if not ref or not ob or ref==ob or ref.type!='MESH' or ob.type!='MESH' or c.object!=ob or ref.mode!='OBJECT' or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'Select separate reference and target meshes; disable Dyntopo'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Enable Global Undo'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; mask_applied=False
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data; mask=mesh.attributes.get('.sculpt_mask')
            if mask and (mask.domain!='POINT' or mask.data_type!='FLOAT'): raise ValueError('Invalid mask attribute')
            if self.cleanup:
                values=np.ones(len(mesh.vertices),dtype=np.float32)
            else:
                if not mask: raise ValueError('Create a mask first')
                values=np.empty(len(mesh.vertices),dtype=np.float32)
                mask.data.foreach_get('value',values)
            hole_kept=0
            if self.cleanup:
                yield 2,'穴の内部を保護中'
                rings=cleanup_protection_rings(s,ref,ob)
                protected_hole=np.zeros(len(mesh.vertices),dtype=bool)
                for i,ring in enumerate(rings):
                    yield 2+3*i/max(1,len(rings)),f'穴の保護 {i+1}/{len(rings)}'
                    part,coords=extraction_footprint(ring,ob,float(s.purge_boundary),conservative=True)
                    protected_hole |= part
                    del part,coords
                # Also protect vertices of faces touching the hole footprint.
                # Only vertices outside this fixed band enter nearest-face testing.
                inside,corners,starts=extraction_faces_inside(mesh,protected_hole)
                if inside.any():
                    counts=np.diff(np.append(starts,len(corners)))
                    protected_hole[corners[np.repeat(inside,counts)]]=True
                hole_kept=int(protected_hole.sum())
                if not hole_kept: raise ValueError('穴の保護範囲と作業メッシュが重なりません。輪郭と位置を確認してください')
                ids=np.flatnonzero((values>=.5)&~protected_hole)
            else:
                ids=np.flatnonzero(values>=.5)
            yield 5,'Building reference BVH'
            rm=ref.data; rm.calc_loop_triangles()
            verts=[ref.matrix_world@v.co for v in rm.vertices]
            tris=[tuple(t.vertices) for t in rm.loop_triangles]
            if not tris: raise ValueError('Reference has no faces')
            tree=BVHTree.FromPolygons(verts,tris,all_triangles=True)
            width=s.purge_boundary
            # Even at zero margin, do not treat a closest point on an open rim as coverage.
            eps=max(1e-7,width*1e-6)
            segments=[]; kd=None; maxhalf=0.
            counts=np.zeros(len(rm.edges),dtype=np.int32)
            ei=np.empty(len(rm.loops),dtype=np.int32); rm.loops.foreach_get('edge_index',ei)
            np.add.at(counts,ei,1)
            for k in np.flatnonzero(counts==1):
                a,b=rm.edges[int(k)].vertices
                x,y=verts[a],verts[b]
                segments.append((x,y))
            if segments:
                kd=KDTree(len(segments))
                for i,(x,y) in enumerate(segments):
                    kd.insert((x+y)*.5,i); maxhalf=max(maxhalf,(y-x).length*.5)
                kd.balance()
            removed=0; opposite=0
            protect_normals=not self.cleanup or s.cleanup_protect_normals
            # Skip normal calculations completely when normal protection is disabled.
            if protect_normals:
                normal_matrix=ob.matrix_world.to_3x3().inverted().transposed()
                orientation=-1.0 if ob.matrix_world.to_3x3().determinant()<0 else 1.0
            for j,k in enumerate(ids):
                if j%2000==0: yield 10+85*j/max(1,len(ids)),f'Checking existing surface {j}/{len(ids)}'
                vtx=mesh.vertices[int(k)]
                p=ob.matrix_world@vtx.co
                # Nearest point on actual reference triangles; no upper/lower distance cutoff.
                q,n,idx,d=tree.find_nearest(p)
                if q is None or n is None or n.length_squared==0: continue
                # Reject strongly opposite-facing walls, but allow internal triangle edges
                # and oblique offsets from rough 作業メッシュ surfaces.
                if protect_normals:
                    vn=normal_matrix@vtx.normal
                    if vn.length_squared>1e-20 and orientation*vn.normalized().dot(n.normalized())<-.5:
                        opposite+=1; continue
                protected=False
                if kd:
                    for _,i,_ in kd.find_range(q,width+maxhalf+eps):
                        x,y=segments[i]; v=y-x
                        t=max(0.,min(1.,(q-x).dot(v)/v.length_squared)) if v.length_squared else 0.
                        if (q-(x+v*t)).length<=width+eps:
                            protected=True; break
                if protected: continue
                values[int(k)]=0.; removed+=1
            yield 98,'Applying mask'
            if mask is None: mask=mesh.attributes.new('.sculpt_mask','FLOAT','POINT')
            mask.data.foreach_set('value',values)
            mesh.update(); ob.update_tag()
            if self.cleanup:
                s.cleanup_ready=True; s.cleanup_ready_target=ob; s.cleanup_ready_source=ref
                mask_applied=True
            self.report({'INFO'},f'穴の保護: {hole_kept} 頂点 / ゴミ判定: {removed} / 逆向き保護: {opposite}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if (sculpt or (self.cleanup and mask_applied)) and c.object==ob and ob.mode=='OBJECT':
                try: bpy.ops.object.mode_set(mode='SCULPT')
                except RuntimeError:
                    self.report({'WARNING'},'マスクは保持されていますが、スカルプトモードに切り替えられませんでした')
            if self.cleanup and mask_applied and c.object==ob and ob.mode=='SCULPT':
                if c.space_data and c.space_data.type=='VIEW_3D':
                    overlay=c.space_data.overlay
                    overlay.show_overlays=True
                    if hasattr(overlay,'show_sculpt_mask'): overlay.show_sculpt_mask=True
            if c.area: c.area.tag_redraw()

class MRS_OT_native_mask_adjust(bpy.types.Operator):
    bl_idname='mrs.native_mask_adjust'
    bl_description="標準スカルプトマスクを拡大・縮小・反転します。拡大と縮小は設定した段数を使用。Sculpt Mode・Dyntopo OFFが必要です。"
    bl_label='Adjust protection mask'
    bl_options={'REGISTER','UNDO'}
    cleanup: BoolProperty(default=False)
    guide: BoolProperty(default=False)
    action: EnumProperty(items=[(k,k,'') for k in ('GROW','SHRINK','INVERT')])
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ob=s.guide_target if self.guide else s.cleanup_target if self.cleanup else s.projection_target
        if self.cleanup and not cleanup_is_ready(s):
            self.report({'ERROR'},'先にゴミ取りマスクを生成してください'); return {'CANCELLED'}
        if not ob or c.object!=ob or ob.mode!='SCULPT' or ob.use_dynamic_topology_sculpting:
            self.report({'ERROR'},'作業メッシュをスカルプトモードにしてください'); return {'CANCELLED'}
        if self.action=='INVERT':
            yield 5,'マスク反転 / Inverting mask'
            return bpy.ops.paint.mask_flood_fill(mode='INVERT')
        total=c.scene.mrs.base_mask_steps
        for i in range(total):
            yield 5+90*i/max(1,total),f'マスク調整 / Adjust mask {i+1}/{total}'
            self._mrs_no_cancel=True
            bpy.ops.sculpt.mask_filter(filter_type='GROW' if self.action=='GROW' else 'SHRINK',iterations=1,auto_iteration_count=False)
        return {'FINISHED'}

def mask_outline_band(mesh,values,steps):
    side=values>=.5
    edges=np.empty(len(mesh.edges)*2,dtype=np.int32)
    mesh.edges.foreach_get('vertices',edges); edges=edges.reshape(-1,2)
    band=np.zeros(len(side),dtype=bool)
    if steps<=0: return band
    crossing=edges[side[edges[:,0]]!=side[edges[:,1]]]
    band[crossing.ravel()]=True
    for _ in range(steps-1):
        prev=band.copy()
        np.logical_or.at(band,edges[:,0],prev[edges[:,1]])
        np.logical_or.at(band,edges[:,1],prev[edges[:,0]])
    return band

class MRS_OT_outline_mask(bpy.types.Operator):
    bl_idname='mrs.outline_mask'
    bl_description="マスク境界の両側に指定段数の輪郭帯を計算します。抽出の重なり代に使います。"
    bl_label='Create mask outline band'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob or c.object!=ob or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'作業メッシュを選択しDyntopoを解除してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data; mask=mesh.attributes.get('.sculpt_mask')
            if not mask: raise ValueError('先にマスクを作成してください')
            values=np.empty(len(mesh.vertices),dtype=np.float32); mask.data.foreach_get('value',values)
            band=mask_outline_band(mesh,values,(0 if ob.get('mrs_hole_mode') else c.scene.mrs.extract_overlap_steps))
            if not band.any(): raise ValueError('マスク境界がありません。輪郭幅を1以上にしてください')
            # Store separately so native inversion never changes the shared band.
            clip_attribute(mesh,'mrs_outline_band','POINT',band)
            mesh.update(); ob.update_tag()
            self.report({'INFO'},f'輪郭帯: {int(band.sum())} 頂点（抽出時に両側へ追加）')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')

class MRS_OT_review_mask(bpy.types.Operator):
    bl_idname='mrs.review_mask'
    bl_description="マスク側・非マスク側・全体の表示を切り替えます。面を削除する操作ではありません。"
    bl_label='Review extraction visibility'
    bl_options={'REGISTER','UNDO'}
    cleanup: BoolProperty(default=False)
    action: EnumProperty(items=[(k,k,'') for k in ('MASKED','UNMASKED','SHOW')])
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ob=s.cleanup_target if self.cleanup else s.projection_target
        if self.cleanup and self.action!='SHOW' and not cleanup_is_ready(s):
            self.report({'ERROR'},'先にゴミ取りマスクを生成してください'); return {'CANCELLED'}
        if not ob or c.object!=ob or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'作業メッシュを選択してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            yield 2,"表示対象を準備 / Preparing visibility"
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data
            hidden=np.zeros(len(mesh.polygons),dtype=bool)
            hv=np.zeros(len(mesh.vertices),dtype=bool)
            if self.action!='SHOW':
                mask=mesh.attributes.get('.sculpt_mask')
                if not mask: raise ValueError('先にマスクを生成してください')
                values=np.empty(len(mesh.vertices),dtype=np.float32); mask.data.foreach_get('value',values)
                if self.cleanup:
                    # Exact complement: remove a face only if all its vertices are unmasked.
                    selected=values>=.5
                    allowed=np.ones(len(values),dtype=bool)
                else:
                    selected=(values>=.5 if self.action=='MASKED' else values<.5)|mask_outline_band(mesh,values,s.extract_overlap_steps)
                    allowed=clip_read(mesh,'mrs_distance_allowed',len(values)) if mesh.attributes.get('mrs_distance_allowed') else np.ones(len(values),dtype=bool)
                    selected &= allowed
                yield 25,"面の表示判定 / Checking faces"
                keep,corners,starts=extraction_faces_inside(mesh,selected)
                if len(starts):
                    keep &= np.logical_and.reduceat(allowed[corners],starts)
                if self.cleanup and self.action=='UNMASKED': keep=~keep
                hidden=~keep
                hv[:]=True
                if len(starts): hv[corners[np.repeat(keep,np.diff(np.append(starts,len(corners))))]]=False
            yield 90,"表示を反映 / Applying visibility"
            clip_attribute(mesh,'.hide_vert','POINT',hv)
            clip_attribute(mesh,'.hide_poly','FACE',hidden)
            mesh.update(); ob.update_tag()
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

class MRS_OT_extract_mask(bpy.types.Operator):
    bl_idname='mrs.extract_mask'
    bl_description="マスクに接する元の面を別オブジェクトとして出力。頂点が1つでもマスク内なら面を保持し、境界の細い三角面の取りこぼしを抑えます。元の形状は保持します。"
    bl_label='Extract masked faces / 面取り出し'
    bl_options={'UNDO'}
    masked: BoolProperty(default=False)
    cleanup: BoolProperty(default=False)
    simple: BoolProperty(default=False,description='現在のマスクだけを抽出。自動輪郭帯・距離条件なし')
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        import bmesh
        s=c.scene.mrs; ob=s.cleanup_target if self.cleanup else s.projection_target
        if self.cleanup and (not self.masked or not cleanup_is_ready(s)):
            self.report({'ERROR'},'先にゴミ取りマスクを生成してください'); return {'CANCELLED'}
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'} or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'投影先を指定し、ダイナミックトポロジーを解除してください'); return {'CANCELLED'}
        if c.object!=ob or c.object.mode not in {'OBJECT','SCULPT'}:
            self.report({'ERROR'},'編集モードを終了してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; bm=bmesh.new(); newmesh=None; newob=None
        try:
            yield 2,"マスクを取得 / Reading mask"
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mask=ob.data.attributes.get('.sculpt_mask')
            if not mask or mask.domain!='POINT' or mask.data_type!='FLOAT': raise ValueError('先に保護マスクを作成してください')
            values=np.empty(len(ob.data.vertices),dtype=np.float32); mask.data.foreach_get('value',values)
            selected=values>=.5 if self.masked else values<.5
            # Recompute from current mask, so manual edits and inversion are safe.
            if not self.cleanup and not self.simple:
                band=mask_outline_band(ob.data,values,s.extract_overlap_steps)
                selected |= band
                if ob.data.attributes.get('mrs_distance_allowed'):
                    selected &= clip_read(ob.data,'mrs_distance_allowed',len(selected))
            if self.simple and not self.cleanup and ob.data.attributes.get('mrs_clip_allowed'):
                raise ValueError('先にマスク反転を実行してください')
            yield 15,"メッシュを読み込み / Reading mesh"
            bm.from_mesh(ob.data); bm.verts.index_update()
            bm.faces.index_update()
            # Keep every original face touching the expanded selection.
            allowed=clip_read(ob.data,'mrs_distance_allowed',len(selected)) if not self.cleanup and not self.simple and ob.data.attributes.get('mrs_distance_allowed') else np.ones(len(selected),dtype=bool)
            keep,corners,starts=extraction_faces_inside(ob.data,selected)
            if len(starts): keep &= np.logical_and.reduceat(allowed[corners],starts)
            remove=[]
            for i,f in enumerate(bm.faces):
                if i%20000==0: yield 35+35*i/max(1,len(keep)),"抽出面を選択 / Selecting faces"
                if not keep[f.index]: remove.append(f)
            yield 72,"余分な面を除去 / Removing faces"
            if remove: bmesh.ops.delete(bm,geom=remove,context='FACES_ONLY')
            bmesh.ops.delete(bm,geom=[v for v in bm.verts if not v.link_faces],context='VERTS')
            if not bm.faces: raise ValueError('保護されていない面がありません')
            yield 90,"新規メッシュへ保存 / Writing mesh"
            suffix='_Clean' if self.cleanup else '_Extract'
            newmesh=bpy.data.meshes.new(ob.data.name+suffix)
            for mat in ob.data.materials: newmesh.materials.append(mat)
            bm.to_mesh(newmesh)
            for name in ('.sculpt_mask','mrs_outline_band','mrs_distance_allowed','mrs_hole_input','mrs_clip_allowed'):
                attr=newmesh.attributes.get(name)
                if attr: newmesh.attributes.remove(attr)
            # Review hides parts of the input; never inherit those hide flags in output.
            for name in ('.hide_vert','.hide_edge','.hide_poly'):
                attr=newmesh.attributes.get(name)
                if attr: newmesh.attributes.remove(attr)
            newmesh.update()
            newob=bpy.data.objects.new(ob.name+suffix,newmesh)
            c.collection.objects.link(newob); newob.matrix_world=ob.matrix_world.copy()
            if not self.cleanup:
                s.cleanup_source=s.projection_source; s.cleanup_target=newob; s.cleanup_ready=False
                # Persist the actual extraction rim on the new object, not just
                # the global currently selected hole (which can change later).
                if s.extraction_batch_ref==s.projection_source and s.extraction_batch_data and s.extraction_filled_target==ob:
                    newob['mrs_cleanup_rim']=s.extraction_batch_data
                    newob['mrs_cleanup_reference']=s.projection_source
                elif s.extraction_rim_ref==s.projection_source and s.extraction_rim_data:
                    newob['mrs_cleanup_rim']=s.extraction_rim_data
                    newob['mrs_cleanup_reference']=s.projection_source
                s.guide_target=newob
            else:
                s.guide_target=newob
                raw=ob.get('mrs_cleanup_rim')
                if raw and ob.get('mrs_cleanup_reference')==s.cleanup_source:
                    newob['mrs_cleanup_rim']=raw
                    newob['mrs_cleanup_reference']=s.cleanup_source
                else:
                    raw=cleanup_protection_raw(s,s.cleanup_source,ob)
                    if raw:
                        newob['mrs_cleanup_rim']=raw
                        newob['mrs_cleanup_reference']=s.cleanup_source
                # Restore full visibility of the input after successful output.
                clip_attribute(ob.data,'.hide_vert','POINT',np.zeros(len(ob.data.vertices),dtype=bool))
                clip_attribute(ob.data,'.hide_poly','FACE',np.zeros(len(ob.data.polygons),dtype=bool))
                ob.data.update(); ob.update_tag()
            if not self.cleanup:
                # Show the extracted result, not the overlapping input mesh.
                # Keep reference and original geometry unchanged.
                for item in c.selected_objects: item.select_set(False)
                newob.select_set(True); c.view_layer.objects.active=newob
                ob.hide_set(True)
            self.report({'INFO'},f'抽出 / Extracted: {len(newmesh.polygons)} faces')
            return {'FINISHED'}
        except Exception as ex:
            if newob: bpy.data.objects.remove(newob,do_unlink=True)
            if newmesh and not newmesh.users: bpy.data.meshes.remove(newmesh)
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            bm.free()
            if sculpt and ob.mode=='OBJECT' and c.object==ob: bpy.ops.object.mode_set(mode='SCULPT')

class MRS_OT_orient_mask(bpy.types.Operator):
    bl_idname='mrs.orient_mask'
    bl_description='マスク範囲を指定し、正しい向きの基準面をクリックします。その面の実際の法線と逆向きの対象面だけを反転します。基準面はマスク外でも可。視点方向は使いません。Escで中止。頂点座標は移動しません。'
    bl_label='Orient masked faces / 面の表裏をそろえる'
    bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        ob=c.object
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or ob.data.shape_keys or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'単独のメッシュを選択し、ダイナミックトポロジーを解除してください'); return {'CANCELLED'}
        if not ob.data.attributes.get('.sculpt_mask'):
            self.report({'ERROR'},'先にマスク範囲を指定してください'); return {'CANCELLED'}
        self.ob=ob; self.area=c.area
        self.scope=c.scene.mrs.orient_scope
        self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d
        self.area.header_text_set('正しい向きの基準面をクリック（マスク外も可） / Esc: cancel')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def modal(self,c,e):
        if getattr(self,"_mrs_key",None) in _mrs_jobs: return mrs_progress_modal(self,c,e)
        if e.type=='ESC':
            self.area.header_text_set(None); return {'CANCELLED'}
        if e.type!='LEFTMOUSE' or e.value!='PRESS': return {'PASS_THROUGH'}
        xy=(e.mouse_x-self.region.x,e.mouse_y-self.region.y)
        if not (0<=xy[0]<self.region.width and 0<=xy[1]<self.region.height): return {'PASS_THROUGH'}
        self.xy=xy; self._mrs_already_modal=True
        return mrs_progress_execute(self,c)
    def cancel(self,c):
        if getattr(self,"_mrs_key",None) in _mrs_jobs: mrs_progress_cancel(self,c)
        self.area.header_text_set(None)
    def _process(self,c):
        import bmesh
        xy=self.xy
        ob=self.ob; sculpt=ob.mode=='SCULPT'; bm=bmesh.new()
        try:
            yield 2,"面を読み込み / Reading faces"
            if c.object!=ob: raise ValueError('対象メッシュが変更されました')
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mask=ob.data.attributes.get('.sculpt_mask')
            values=np.empty(len(ob.data.vertices),dtype=np.float32)
            mask.data.foreach_get('value',values)
            bm.from_mesh(ob.data); bm.verts.index_update(); bm.faces.index_update(); bm.faces.ensure_lookup_table()
            test=all if self.scope=='FULL' else any
            allowed=set()
            for i,f in enumerate(bm.faces):
                if i%20000==0: yield 10+25*i/max(1,len(bm.faces)),"マスク面を選択 / Selecting faces"
                if test(values[v.index]>=.5 for v in f.verts): allowed.add(f)
            if not allowed: raise ValueError('対象のマスク面がありません。範囲を確認してください')
            direction=vu.region_2d_to_vector_3d(self.region,self.rv,xy)
            origin=vu.region_2d_to_origin_3d(self.region,self.rv,xy)
            inv=ob.matrix_world.inverted()
            # Pick the actual visible face of this object, even outside the mask.
            visible=[f for f in bm.faces if not f.hide]
            if not visible: raise ValueError('表示されている面がありません')
            bm.verts.ensure_lookup_table()
            yield 37,"基準面を検索 / Finding reference face"
            tree=BVHTree.FromPolygons([v.co.copy() for v in bm.verts],[tuple(v.index for v in f.verts) for f in visible])
            hit,_,idx,_=tree.ray_cast(inv@origin,(inv.to_3x3()@direction).normalized())
            if idx is None: raise ValueError('基準にする面をクリックしてください')
            seed=visible[idx]
            bm.normal_update()
            # World-space geometric normals, including mirrored object transforms.
            # The clicked polygon's existing winding is authoritative, never the view.
            normal_matrix=inv.to_3x3().transposed()
            sign=-1.0 if ob.matrix_world.to_3x3().determinant()<0 else 1.0
            def world_normal(f):
                n=normal_matrix@f.normal
                return sign*n.normalized() if n.length_squared>1e-20 else None
            reference=world_normal(seed)
            if reference is None: raise ValueError('基準面の法線が計算できません。別の面をクリックしてください')
            flips=set(); grazing=0; degenerate=0
            for i,f in enumerate(allowed):
                if i%10000==0: yield 45+45*i/max(1,len(allowed)),"面の向きを判定 / Checking orientation"
                if f==seed: continue
                n=world_normal(f)
                if n is None: degenerate+=1; continue
                score=n.dot(reference)
                if score<-1e-6: flips.add(f)
                elif abs(score)<=1e-6: grazing+=1
            yield 94,"面の向きを反映 / Applying orientation"
            if flips:
                bmesh.ops.reverse_faces(bm,faces=list(flips))
                bm.normal_update()
            check=world_normal(seed)
            if check is None or check.dot(reference)<.99999: raise ValueError('基準面の向きが変化しました。変更は保存していません')
            if flips:
                bm.to_mesh(ob.data); ob.data.update(); ob.update_tag()
            c.space_data.overlay.show_overlays=True
            c.space_data.overlay.show_face_orientation=True
            self.report({'INFO'},f'対象面: {len(allowed)} / 反転: {len(flips)} / 直交・退化で維持: {grazing+degenerate}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            bm.free()
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            self.area.header_text_set(None)

class MRS_OT_debris(bpy.types.Operator):
    bl_idname='mrs.debris'
    bl_description="指定条件を満たす連結成分をゴミとして処理します。"
    bl_label='Floating debris'
    bl_options={'REGISTER','UNDO'}
    remove: BoolProperty(default=False)
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        import bmesh
        ob=c.object; s=c.scene.mrs
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'} or ob==s.projection_source or ob.data.users>1 or ob.data.shape_keys:
            self.report({'ERROR'},'Select a single-user target mesh without shape keys / 対象メッシュを選択してください'); return {'CANCELLED'}
        if ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting:
            self.report({'ERROR'},'Disable Dyntopo first / ダイナミックトポロジーを解除してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; bm=bmesh.new()
        try:
            yield 2,"メッシュを読み込み / Reading mesh"
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            bm.from_mesh(ob.data)
            bm.verts.index_update()
            remaining=set(bm.verts); components=[]
            visited=0; total=len(remaining)
            while remaining:
                v=remaining.pop(); group=[v]; stack=[v]; faces=set()
                while stack:
                    v=stack.pop(); faces.update(v.link_faces); visited+=1
                    if visited%10000==0: yield 10+65*visited/max(1,total),"連結成分を探索 / Finding components"
                    for e in v.link_edges:
                        w=e.other_vert(v)
                        if w in remaining: remaining.remove(w); group.append(w); stack.append(w)
                components.append((group,faces))
            if not components: return {'CANCELLED'}
            # Preserve the largest component by face count, then vertex count.
            main=max(range(len(components)),key=lambda i:(len(components[i][1]),len(components[i][0])))
            def area(f):
                p=[ob.matrix_world@v.co for v in f.verts]
                return sum((p[i]-p[0]).cross(p[i+1]-p[0]).length*.5 for i in range(1,len(p)-1))
            candidates=[]
            for i,(vs,fs) in enumerate(components):
                if i%100==0: yield 75+15*i/max(1,len(components)),"ゴミ候補を確認 / Finding debris"
                if i==main: continue
                if s.debris_all or (len(fs)<=s.debris_faces and (s.debris_area==0 or sum(area(f) for f in fs)<=s.debris_area)):
                    candidates.extend(vs)
            ids=sorted(v.index for v in candidates)
            import hashlib
            signature=hashlib.sha256(repr((len(bm.verts),len(bm.edges),len(bm.faces),ids,s.debris_faces,s.debris_area,s.debris_all)).encode()).hexdigest()
            yield 95,"結果を反映 / Applying result"
            if self.remove:
                if ob.get('mrs_debris_preview')!=signature:
                    self.report({'WARNING'},'Preview candidates first / 先に削除候補を確認してください'); return {'CANCELLED'}
                bmesh.ops.delete(bm,geom=candidates,context='VERTS')
                bm.to_mesh(ob.data); ob.pop('mrs_debris_preview',None)
            else:
                mask=ob.data.attributes.get('.sculpt_mask')
                if not mask: mask=ob.data.attributes.new('.sculpt_mask','FLOAT','POINT')
                values=np.zeros(len(bm.verts),dtype=np.float32); values[ids]=1
                mask.data.foreach_set('value',values)
                ob.data.vertices.foreach_set('select',[bool(x) for x in values])
                ob['mrs_debris_preview']=signature
            ob.data.update()
            self.report({'INFO'},f'Floating debris / 浮遊ゴミ: {len(ids)} vertices')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            bm.free()
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')


class MRS_OT_bridge(bpy.types.Operator):
    bl_idname='mrs.bridge'
    bl_description="外周順に3点以上を指定して三角形パッチを生成します。Enterで確定。"
    bl_label='Mesh Bridge / メッシュブリッジ'
    bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        if c.area.type!='VIEW_3D' or not c.object or c.object.type!='MESH' or c.object.mode!='OBJECT':
            self.report({'ERROR'},'Select mesh in Object Mode / オブジェクトモードでメッシュを選択'); return {'CANCELLED'}
        self.target=c.object; self.area=c.area
        self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d
        self.points=[]; self.undo=[]; self.redo=[]; self.cache=None
        self.h1=bpy.types.SpaceView3D.draw_handler_add(self.draw3,(),'WINDOW','POST_VIEW')
        self.h2=bpy.types.SpaceView3D.draw_handler_add(self.draw2,(),'WINDOW','POST_PIXEL')
        self.area.header_text_set('Click boundary in order / Ctrl+Z / Ctrl+Shift+Z / Enter / Esc')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def geometry(self):
        from mathutils.geometry import tessellate_polygon
        import math
        spacing=bpy.context.scene.mrs.bridge_spacing
        key=(tuple(tuple(p) for p in self.points),spacing)
        if self.cache and self.cache[0]==key: return self.cache[1:]
        p=self.points
        if len(p)<3: return [],[]
        if len(p)==4:
            a,b,c,d=p
            n=max(1,min(256,math.ceil(max((b-a).length,(c-d).length)/spacing)))
            m=max(1,min(256,math.ceil(max((d-a).length,(c-b).length)/spacing)))
            v=[a.lerp(b,i/n).lerp(d.lerp(c,i/n),j/m) for j in range(m+1) for i in range(n+1)]
            f=[]
            for j in range(m):
                for i in range(n):
                    k=j*(n+1)+i; l=k+n+1; f.extend([(k,k+1,l+1),(k,l+1,l)])
        else:
            v=list(p); f=[tuple(t) for t in tessellate_polygon([v])]
            # Uniform midpoint refinement, sharing edge vertices.
            for _ in range(8):
                if not f or len(f)*4>131072 or max((v[a]-v[b]).length for t in f for a,b in zip(t,t[1:]+t[:1]))<=spacing: break
                mids={}; nf=[]
                def mid(a,b):
                    k=tuple(sorted((a,b)))
                    if k not in mids: mids[k]=len(v); v.append((v[a]+v[b])*.5)
                    return mids[k]
                for a,b,c in f:
                    x,y,z=mid(a,b),mid(b,c),mid(c,a); nf.extend([(a,x,z),(x,b,y),(z,y,c),(x,y,z)])
                f=nf
        self.cache=(key,v,f); return v,f
    def draw3(self):
        if bpy.context.area!=self.area or not self.points: return
        sh=gpu.shader.from_builtin('UNIFORM_COLOR'); sh.bind()
        gpu.state.blend_set('ALPHA')
        try:
            sh.uniform_float('color',(1,.65,.1,1)); gpu.state.point_size_set(9)
            batch_for_shader(sh,'POINTS',{'pos':self.points}).draw(sh)
            if len(self.points)>1: batch_for_shader(sh,'LINE_STRIP',{'pos':self.points+([self.points[0]] if len(self.points)>2 else [])}).draw(sh)
            v,f=self.geometry()
            if f:
                sh.uniform_float('color',(.1,.8,.55,.25)); batch_for_shader(sh,'TRIS',{'pos':v},indices=f).draw(sh)
                edges=list({tuple(sorted((t[i],t[(i+1)%3]))) for t in f for i in range(3)})
                sh.uniform_float('color',(.1,.6,.4,.8)); batch_for_shader(sh,'LINES',{'pos':v},indices=edges).draw(sh)
        finally:
            gpu.state.point_size_set(1); gpu.state.blend_set('NONE')
    def draw2(self):
        import blf
        if bpy.context.area!=self.area: return
        for i,p in enumerate(self.points):
            q=vu.location_3d_to_region_2d(self.region,self.rv,p)
            if q is not None:
                blf.position(0,q.x+8,q.y+8,0); blf.size(0,14); blf.color(0,1,.7,.1,1); blf.draw(0,str(i+1))
    def finish(self):
        bpy.types.SpaceView3D.draw_handler_remove(self.h1,'WINDOW')
        bpy.types.SpaceView3D.draw_handler_remove(self.h2,'WINDOW')
        self.area.header_text_set(None); self.area.tag_redraw()
    def modal(self,c,e):
        if e.value!='PRESS': return {'PASS_THROUGH'}
        if e.type=='ESC': self.finish(); return {'CANCELLED'}
        if e.ctrl and e.type=='Z':
            src,dst=(self.redo,self.undo) if e.shift else (self.undo,self.redo)
            if src: dst.append(list(self.points)); self.points=src.pop()
        elif e.type in {'RET','NUMPAD_ENTER'}:
            try:
                v,f=self.geometry()
                if not f: self.report({'WARNING'},'Choose at least 3 boundary points'); return {'RUNNING_MODAL'}
                mesh=bpy.data.meshes.new('Bridge patch'); mesh.from_pydata(v,[],f); mesh.update()
                ob=bpy.data.objects.new('Bridge patch',mesh); c.collection.objects.link(ob); ob.color=(.15,.8,.55,1)
                self.finish(); return {'FINISHED'}
            except Exception as ex: self.report({'ERROR'},str(ex)); return {'RUNNING_MODAL'}
        elif e.type=='BACK_SPACE':
            if self.points: self.undo.append(list(self.points)); self.redo.clear(); self.points.pop()
        elif e.type=='LEFTMOUSE':
            x=e.mouse_x-self.region.x; y=e.mouse_y-self.region.y
            if not (0<=x<self.region.width and 0<=y<self.region.height): return {'PASS_THROUGH'}
            for i,p in enumerate(self.points):
                q=vu.location_3d_to_region_2d(self.region,self.rv,p)
                if q is not None and (q-Vector((x,y))).length<14:
                    self.undo.append(list(self.points)); self.redo.clear(); self.points.pop(i); self.area.tag_redraw(); return {'RUNNING_MODAL'}
            origin=vu.region_2d_to_origin_3d(self.region,self.rv,(x,y)); direction=vu.region_2d_to_vector_3d(self.region,self.rv,(x,y))
            obj=self.target.evaluated_get(c.evaluated_depsgraph_get()); inv=obj.matrix_world.inverted()
            hit,loc,_,_=obj.ray_cast(inv@origin,(inv.to_3x3()@direction).normalized())
            if hit: self.undo.append(list(self.points)); self.redo.clear(); self.points.append(obj.matrix_world@loc)
        else: return {'PASS_THROUGH'}
        self.area.tag_redraw(); return {'RUNNING_MODAL'}


def bridge_chain_data(ob, edges):
    """Order a connected boundary chain according to the existing face winding."""
    import bmesh
    bm=bmesh.from_edit_mesh(ob.data)
    bm.verts.index_update()
    adj={}; directed=set()
    for e in edges:
        if not e.is_boundary:
            raise ValueError('Select only open boundary edges / 開いた境界辺のみ選択してください')
        a,b=(v.index for v in e.verts)
        adj.setdefault(a,[]).append(b); adj.setdefault(b,[]).append(a)
        loop=next(iter(e.link_loops))
        directed.add((loop.vert.index,loop.link_loop_next.vert.index))
    ends=[k for k,v in adj.items() if len(v)==1]
    if any(len(v)>2 for v in adj.values()) or len(ends) not in (0,2):
        raise ValueError('Select one unbranched boundary / 分岐のない境界線を1本選択してください')
    closed=not ends
    start=min(ends or list(adj))
    order=[start]; seen={start}; prev=None; cur=start
    while True:
        nxt=[k for k in adj[cur] if k!=prev and k not in seen]
        if not nxt: break
        k=min(nxt); order.append(k); seen.add(k); prev,cur=cur,k
    if len(order)!=len(adj) or (closed and start not in adj[cur]):
        raise ValueError('Select a single connected chain / 連続する境界線を1本だけ選択してください')
    pairs=list(zip(order,order[1:]+([order[0]] if closed else [])))
    if all((b,a) in directed for a,b in pairs):
        order.reverse()
    elif not all((a,b) in directed for a,b in pairs):
        raise ValueError('Inconsistent face orientation / 面の表裏をそろえてください')
    bm.verts.ensure_lookup_table()
    return dict(ids=order,closed=closed,coords=[list(bm.verts[i].co) for i in order],
                counts=[len(bm.verts),len(bm.edges),len(bm.faces)])

def bridge_read(ob, raw):
    if not ob or ob.type!='MESH' or ob.mode!='OBJECT' or not raw:
        raise ValueError('Register both boundaries, then use Object Mode / 両境界を登録してオブジェクトモードへ')
    if any(m.show_viewport for m in ob.modifiers) or ob.data.shape_keys:
        raise ValueError('Apply modifiers or use raw mesh copies / モディファイア・シェイプキーのないメッシュを使用')
    mesh=ob.data; d=json.loads(raw); ids=d['ids']
    if d['counts']!=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)]:
        raise ValueError('Topology changed; register again / メッシュ変更後は境界を再登録')
    for k,co in zip(ids,d['coords']):
        if (mesh.vertices[k].co-Vector(co)).length>1e-7:
            raise ValueError('Boundary changed; register again / 境界を再登録')
    # Check that the selected edges are still open and correctly oriented.
    ne=len(mesh.edges); nl=len(mesh.loops)
    ev=np.empty(ne*2,dtype=np.int32); mesh.edges.foreach_get('vertices',ev)
    le=np.empty(nl,dtype=np.int32); mesh.loops.foreach_get('edge_index',le)
    counts=np.bincount(le,minlength=ne)
    pairs=list(zip(ids,ids[1:]+([ids[0]] if d['closed'] else [])))
    want={tuple(sorted(pair)):pair for pair in pairs}
    found={}
    for i in np.flatnonzero(counts==1):
        key=tuple(sorted(map(int,ev[2*i:2*i+2])))
        if key in want: found[int(i)]=want[key]
    if len(found)!=len(want): raise ValueError('Boundary no longer open / 境界が変化しました。再登録してください')
    lv=np.empty(nl,dtype=np.int32); mesh.loops.foreach_get('vertex_index',lv)
    starts=np.empty(len(mesh.polygons),dtype=np.int32); mesh.polygons.foreach_get('loop_start',starts)
    selected=np.isin(le,np.fromiter(found,dtype=np.int32))
    for j in np.flatnonzero(selected):
        f=int(np.searchsorted(starts,j,side='right')-1)
        end=int(starts[f+1]) if f+1<len(starts) else nl
        nxt=j+1 if j+1<end else int(starts[f])
        if (int(lv[j]),int(lv[nxt]))!=found[int(le[j])]:
            raise ValueError('Face winding changed; register again / 面の表裏変更後は再登録')
    if ob.matrix_world.to_3x3().determinant()<0: ids=list(reversed(ids))
    return ids,d['closed'],[ob.matrix_world@mesh.vertices[i].co for i in ids]

def bridge_strip(a,b,closed,offset,smooth_steps):
    """Zipper along arc length; input B is already in opposite winding."""
    na,nb=len(a),len(b)
    if closed:
        start=min(range(nb),key=lambda j:(a[0]-b[j]).length_squared)
        start=(start+offset)%nb
        b_order=list(range(start,nb))+list(range(start))
    else:
        b_order=list(range(nb))
        same=(a[0]-b[0]).length+(a[-1]-b[-1]).length
        reverse=(a[0]-b[-1]).length+(a[-1]-b[0]).length
        if reverse+1e-7<same*.65:
            raise ValueError('Boundary directions disagree; check face orientation / 面の表裏を確認してください')
    bi=b_order+([b_order[0]] if closed else [])
    ai=list(range(na))+([0] if closed else [])
    coords=list(a)+list(b)
    def arc(seq):
        ds=[0.]
        for x,y in zip(seq,seq[1:]): ds.append(ds[-1]+(coords[x]-coords[y]).length)
        if ds[-1]<=1e-12: raise ValueError('Zero length boundary / 境界長がゼロです')
        return [v/ds[-1] for v in ds]
    bi=[na+x for x in bi]; aa,bb=arc(ai),arc(bi)
    i=j=0; faces=[]
    while i<len(ai)-1 or j<len(bi)-1:
        take_a=j==len(bi)-1 or (i<len(ai)-1 and aa[i+1]<bb[j+1])
        if i<len(ai)-1 and j<len(bi)-1 and abs(aa[i+1]-bb[j+1])<1e-8:
            take_a=(coords[ai[i+1]]-coords[bi[j]]).length_squared <= (coords[ai[i]]-coords[bi[j+1]]).length_squared
        if take_a:
            faces.append((ai[i+1],ai[i],bi[j])); i+=1
        else:
            faces.append((ai[i],bi[j],bi[j+1])); j+=1
    # Add midpoint vertices only along cross-seam edges; never split measured boundary edges.
    if smooth_steps:
        mids={}; refined=[]
        def midpoint(x,y):
            key=tuple(sorted((x,y)))
            if key not in mids:
                mids[key]=len(coords); coords.append((coords[x]+coords[y])*.5)
            return mids[key]
        for t in faces:
            for k in range(3):
                x,y,z=t[k],t[(k+1)%3],t[(k+2)%3]
                if (x<na)==(y<na): break
            u=midpoint(y,z); v=midpoint(z,x)
            refined.extend([(x,y,u),(x,u,v),(v,u,z)])
        faces=refined
        adj=[set() for _ in coords]
        for t in faces:
            for x,y in zip(t,t[1:]+t[:1]): adj[x].add(y); adj[y].add(x)
        for _ in range(smooth_steps):
            new=list(coords)
            for k in range(na+nb,len(coords)):
                ns=adj[k]
                if ns: new[k]=coords[k]*.5+sum((coords[x] for x in ns),Vector((0,0,0)))*(.5/len(ns))
            coords=new
    for x,y,z in faces:
        e1=coords[y]-coords[x]; e2=coords[z]-coords[x]
        if e1.cross(e2).length_squared<=1e-24:
            raise ValueError('Degenerate bridge; trim overlapping or coincident rims / 重複する境界を整理してください')
    return coords,faces

_bridge_preview_handlers=set()

def bridge_raw_loop(ob,ids):
    mesh=ob.data
    return json.dumps(dict(ids=list(ids),closed=True,coords=[list(mesh.vertices[i].co) for i in ids],counts=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)]))

def local_fill_selected_rims(objects):
    """Read only manually selected, visible open edges in multi-object Edit Mode."""
    import bmesh
    result=[]
    for ob in objects:
        if ob.data.users!=1 or ob.data.shape_keys or any(m.show_viewport for m in ob.modifiers):
            raise ValueError('共有データ・未適用モディファイア・シェイプキーのないメッシュを使用してください')
        bm=bmesh.from_edit_mesh(ob.data)
        bm.verts.index_update(); bm.verts.ensure_lookup_table()
        edges=[e for e in bm.edges if e.select and not e.hide and e.is_boundary]
        if not edges: continue
        adj={}; directed=set()
        for e in edges:
            x,y=(v.index for v in e.verts)
            adj.setdefault(x,[]).append(y); adj.setdefault(y,[]).append(x)
            lp=next(iter(e.link_loops))
            directed.add((lp.vert.index,lp.link_loop_next.vert.index))
        if any(len(v)>2 for v in adj.values()): raise ValueError('分岐のない境界辺を選択してください')
        remaining=set(adj)
        while remaining:
            root=min(remaining); component={root}; queue=[root]; remaining.remove(root)
            while queue:
                for v in adj[queue.pop()]:
                    if v in remaining: remaining.remove(v); component.add(v); queue.append(v)
            ends=[i for i in component if len(adj[i])==1]
            if len(ends) not in (0,2): raise ValueError('境界の選択が途切れています')
            closed=not ends
            start=min(ends or component); ids=[start]; seen={start}
            while True:
                nxt=[i for i in adj[ids[-1]] if i not in seen]
                if not nxt: break
                ids.append(nxt[0]); seen.add(nxt[0])
            if len(ids)!=len(component) or (closed and start not in adj[ids[-1]]):
                raise ValueError('境界を1本ずつ連続して選択してください')
            pairs=list(zip(ids,ids[1:]+(ids[:1] if closed else [])))
            if all((y,x) in directed for x,y in pairs): ids.reverse()
            elif not all((x,y) in directed for x,y in pairs): raise ValueError('境界周辺の面の向きが不揃いです')
            if ob.matrix_world.to_3x3().determinant()<0: ids.reverse()
            if closed and len(ids)<3: raise ValueError('閉じた境界は3頂点以上必要です')
            result.append((ob,ids,closed,[ob.matrix_world@bm.verts[i].co for i in ids]))
    return result

def local_fill_fixed_edges(n,closed,offset=0):
    return {tuple(sorted((offset+i,offset+j))) for i,j in zip(range(n),list(range(1,n))+([0] if closed else []))}

def local_fill_disk(points,spacing):
    """Constrained triangulation of one selected rim; exact 3D rim retained."""
    from mathutils.geometry import delaunay_2d_cdt
    n=len(points)
    if n>30000: raise ValueError('境界は30000頂点まで')
    p=np.asarray(points,dtype=np.float64); origin=p.mean(0)
    scale=float(np.max(np.linalg.norm(p-origin,axis=1)))
    if scale<1e-12: raise ValueError('境界が小さすぎます')
    q=(p-origin)/scale
    _,sing,axes=np.linalg.svd(q,full_matrices=False)
    normal=-np.cross(q,np.roll(q,-1,axis=0)).sum(0)
    if sing[1]<1e-8 or np.linalg.norm(normal)<1e-10: raise ValueError('境界の投影面を決定できません')
    z=axes[2] if axes[2]@normal>0 else -axes[2]
    u=axes[0]; v=np.cross(z,u); frame=np.column_stack((u,v,z))
    local=q@frame; xy=local[:,:2]; lo=xy.min(0); hi=xy.max(0)
    step=max(spacing/scale,float(max(hi-lo))/100,1e-8)
    inputs=[Vector(tuple(t)) for t in xy]
    for x in np.arange(lo[0]+step*.5,hi[0],step):
        for y in np.arange(lo[1]+step*.5,hi[1],step): inputs.append(Vector((float(x),float(y))))
    vs,es,fs,ov,oe,of=delaunay_2d_cdt(inputs,[],[list(range(n))],1,1e-8,True)
    faces=[tuple(f) for f,parents in zip(fs,of) if len(f)==3 and 0 in parents]
    if not faces: raise ValueError('穴を三角形化できません')
    rim={}
    for i,parents in enumerate(ov):
        ids=[k for k in parents if k<n]
        if len(ids)>1: raise ValueError('投影した境界が重なっています')
        if ids: rim[ids[0]]=i
    if len(rim)!=n: raise ValueError('境界を維持できません')
    used={i for f in faces for i in f}; order=[rim[i] for i in range(n)]
    if not set(order).issubset(used): raise ValueError('境界が欠落しています')
    order+=sorted(used-set(order)); remap={i:j for j,i in enumerate(order)}
    positions=np.asarray([vs[i] for i in order],dtype=np.float64)
    positions[:n]=xy
    faces=[tuple(remap[i] for i in f) for f in faces]
    oriented=[]
    for f in faces:
        a,b,c=positions[list(f)]; ab=b-a; ac=c-a
        oriented.append(f if ab[0]*ac[1]-ab[1]*ac[0]>0 else (f[0],f[2],f[1]))
    # Harmonic height interpolation: existing rim heights fixed, only interior inferred.
    h=np.zeros(len(order),dtype=np.float64); h[:n]=local[:,2]
    h[n:]=float(np.mean(h[:n]))
    edges={tuple(sorted((a,b))) for f in oriented for a,b in zip(f,f[1:]+f[:1])}
    ee=np.asarray(list(edges),dtype=np.int32); a,b=ee[:,0],ee[:,1]
    i=np.concatenate((a,b)); j=np.concatenate((b,a))
    w=1/np.maximum(np.linalg.norm(positions[i]-positions[j],axis=1),1e-8)
    total=np.bincount(i,weights=w,minlength=len(h))
    for _ in range(200):
        if len(h)==n: break
        nh=np.bincount(i,weights=w*h[j],minlength=len(h))/np.maximum(total,1e-12)
        delta=float(np.max(np.abs(nh[n:]-h[n:])))
        h[n:]=nh[n:]
        if delta<1e-7: break
    world=(np.column_stack((positions,h))@frame.T)*scale+origin
    return list(points)+[Vector(x) for x in world[n:]],oriented

def local_fill_refine_steps(coords,faces,fixed,spacing,smooth,nrim):
    """Refine long interior edges only; never subdivide an existing rim."""
    coords=list(coords); faces=list(faces)
    for step in range(6):
        yield .65*step/6,"面を細分化 / Refining patch"
        split={}
        for f in faces:
            for a,b in zip(f,f[1:]+f[:1]):
                k=tuple(sorted((a,b)))
                if k not in fixed and k not in split and (coords[a]-coords[b]).length>spacing*1.5:
                    split[k]=None
        if not split or len(faces)*4>200000: break
        for a,b in split:
            split[(a,b)]=len(coords); coords.append((coords[a]+coords[b])*.5)
        out=[]
        for a,b,c in faces:
            x=split.get(tuple(sorted((a,b)))); y=split.get(tuple(sorted((b,c)))); z=split.get(tuple(sorted((c,a))))
            k=sum(t is not None for t in (x,y,z))
            if k==0: out.append((a,b,c))
            elif k==3: out.extend(((a,x,z),(x,b,y),(z,y,c),(x,y,z)))
            elif k==1:
                if x is not None: out.extend(((a,x,c),(x,b,c)))
                elif y is not None: out.extend(((b,y,a),(y,c,a)))
                else: out.extend(((c,z,b),(z,a,b)))
            else:
                if x is None: a,b,c,x,y,z=b,c,a,y,z,x
                elif y is None: a,b,c,x,y,z=c,a,b,z,x,y
                out.extend(((b,y,x),(a,x,c),(x,y,c)))
        faces=out
    if smooth and len(coords)>nrim:
        adj=[set() for _ in coords]
        for f in faces:
            for a,b in zip(f,f[1:]+f[:1]): adj[a].add(b); adj[b].add(a)
        for step in range(smooth):
            yield .65+.35*step/max(1,smooth),"平滑化 / Smoothing patch"
            new=list(coords)
            for i in range(nrim,len(coords)):
                if adj[i]: new[i]=coords[i]*.5+sum((coords[j] for j in adj[i]),Vector((0,0,0)))*(.5/len(adj[i]))
            coords=new
    return coords,faces

def local_fill_validate(coords,faces,fixed,closed):
    counts={}
    for f in faces:
        a,b,c=f
        if len(set(f))!=3 or (coords[b]-coords[a]).cross(coords[c]-coords[a]).length_squared<=1e-24:
            raise ValueError('退化した面が生成されました。境界の重複を確認してください')
        for x,y in zip(f,f[1:]+f[:1]):
            key=tuple(sorted((x,y))); counts[key]=counts.get(key,0)+1
    boundary={k for k,v in counts.items() if v==1}
    if not faces or not fixed.issubset(boundary) or any(v>2 for v in counts.values()) or (closed and boundary!=fixed):
        raise ValueError('境界を正しく接合できませんでした')

class MRS_OT_bridge_seam(bpy.types.Operator):
    bl_idname='mrs.bridge_seam'
    bl_label='Local hole fill / 2メッシュ間穴埋め'
    bl_description='編集モードで手動選択した境界辺だけを使う。Enterで穴埋め・接合面を作業メッシュに追加。1メッシュでも2メッシュでも可。プレビューなし'
    bl_options={'REGISTER','UNDO','BLOCKING'}

    @classmethod
    def poll(cls,c):
        return c.mode=='EDIT_MESH' and c.object is not None and c.object.type=='MESH'

    def invoke(self,c,e):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
        self.area=c.area; self.target=c.object
        self.area.header_text_set('選択した境界で穴埋め：Enter 適用 / Esc 中止')
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def finish(self):
        if getattr(self,'area',None): self.area.header_text_set(None); self.area.tag_redraw()

    def cancel(self,c):
        if getattr(self,"_mrs_key",None) in _mrs_jobs: mrs_progress_cancel(self,c)
        self.finish()

    def modal(self,c,e):
        if getattr(self,'_mrs_key',None) in _mrs_jobs: return mrs_progress_modal(self,c,e)
        if c.mode!='EDIT_MESH' or c.object!=self.target:
            self.finish(); return {'CANCELLED'}
        if e.type=='ESC' and e.value=='PRESS': self.finish(); return {'CANCELLED'}
        if e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS':
            self.finish(); self._mrs_already_modal=True; return self.execute(c)
        return {'PASS_THROUGH'}

    execute=mrs_progress_execute
    def _process(self,c):
        import bmesh
        s=c.scene.mrs; target=c.object
        if c.mode!='EDIT_MESH' or not target or not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'編集モード・Global Undoが必要です'); return {'CANCELLED'}
        try:
            yield 2,"境界を取得 / Reading rims"
            objects=[o for o in c.objects_in_mode_unique_data if o.type=='MESH']
            if not 1<=len(objects)<=2: raise ValueError('編集対象メッシュは1つまたは2つにしてください')
            if target not in objects or target.data.users!=1: raise ValueError('作業メッシュをアクティブにしてください')
            rims=local_fill_selected_rims(objects)
            if len(rims) not in (1,2): raise ValueError('連続した境界を1本または2本選択してください')
            sources=[]; points=[]
            for ob,ids,closed,pts in rims:
                sources.extend((ob,i) for i in ids); points.extend(pts)
            nrim=len(points); spacing=float(s.bridge_spacing)
            first=rims[0]; fixed=local_fill_fixed_edges(len(first[1]),first[2])
            yield 12,"面を生成 / Generating surface"
            if len(rims)==1:
                if not first[2]: raise ValueError('単独の穴は閉じた境界を選択してください')
                coords,faces=local_fill_disk(first[3],spacing); closed=True
                # The disk triangulation already uses the requested spacing.
            else:
                second=rims[1]
                if first[2]!=second[2]: raise ValueError('両方を閉じた輪、または両方を開いた境界にしてください')
                closed=first[2]; nb=len(second[1])
                # The zipper expects opposite boundary direction on the second side.
                sources=sources[:len(first[1])]+list(reversed(sources[len(first[1]):]))
                fixed |= local_fill_fixed_edges(nb,closed,len(first[1]))
                coords,faces=bridge_strip(first[3],list(reversed(second[3])),closed,0,0)
            steps=local_fill_refine_steps(coords,faces,fixed,spacing,s.bridge_smooth,nrim)
            while True:
                try: fraction,stage=next(steps)
                except StopIteration as done:
                    coords,faces=done.value; break
                yield 20+65*fraction,stage
            yield 90,"面を検証 / Validating patch"
            local_fill_validate(coords,faces,fixed,closed)
            yield 96,"接合面を反映 / Applying patch"
            self.apply_patch(target,sources,coords,faces)
            self.report({'INFO'},f'作業メッシュに {len(faces)} 三角面を追加')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

    def apply_patch(self,target,sources,coords,faces):
        import bmesh
        bm=bmesh.from_edit_mesh(target.data); bm.verts.ensure_lookup_table()
        inv=target.matrix_world.inverted()
        flip=target.matrix_world.to_3x3().determinant()<0
        existing={i:bm.verts[k] for i,(ob,k) in enumerate(sources) if ob==target}
        mapping=[]; newverts=[]; newfaces=[]; newedges=[]
        # Reuse actual working-mesh rim vertices; other object rims are copied
        # by world coordinate. Separate measured objects cannot share indices.
        try:
            for i,p in enumerate(coords):
                if i in existing:
                    mapping.append(existing[i])
                else:
                    v=bm.verts.new(inv@p); newverts.append(v); mapping.append(v)
            for f in faces:
                vs=[mapping[i] for i in (tuple(reversed(f)) if flip else f)]
                for a,b in zip(vs,vs[1:]+vs[:1]):
                    edge=bm.edges.get((a,b))
                    if edge and len(edge.link_faces)>=2: raise ValueError('接合先の辺が非多様体になります')
                before={frozenset((a,b)):bm.edges.get((a,b)) for a,b in zip(vs,vs[1:]+vs[:1])}
                face=bm.faces.new(vs); newfaces.append(face)
                for edge in face.edges:
                    if before.get(frozenset(edge.verts)) is None: newedges.append(edge)
            tag=bm.faces.layers.int.get('mrs_local_patch') or bm.faces.layers.int.new('mrs_local_patch')
            for f in newfaces: f[tag]=1
            bm.normal_update()
            bmesh.update_edit_mesh(target.data,loop_triangles=True,destructive=True)
        except Exception:
            for f in reversed(newfaces):
                if f.is_valid: bm.faces.remove(f)
            for e in reversed(newedges):
                if e.is_valid and not e.link_faces: bm.edges.remove(e)
            for v in reversed(newverts):
                if v.is_valid: bm.verts.remove(v)
            bmesh.update_edit_mesh(target.data,loop_triangles=True,destructive=True)
            raise


# The extraction wizard is UI only: the same existing operators do the work.
# Steps are explicit, so a cancelled long-running operation never advances the UI.

# Simple extraction: choose a rim, use the same projected polygon footprint as
# the old clipping region, then transfer the boolean region into a native mask.
# No per-vertex nearest-neighbor/normal tests, no custom painting session.
_region_cache={}
def extraction_rim(s):
    ref=s.projection_source
    if not ref or ref.type!='MESH' or ref.mode!='OBJECT': raise ValueError('基準メッシュをObject Modeにしてください')
    if any(m.show_viewport for m in ref.modifiers) or ref.data.shape_keys:
        raise ValueError('基準メッシュのモディファイアを適用してください')
    if s.extraction_rim_ref==ref and s.extraction_rim_data:
        raw=s.extraction_rim_data
    elif s.guide_source==ref and s.guide_boundary_data:
        raw=s.guide_boundary_data
    else: raise ValueError('穴の輪郭を選択するか、共通の穴の境界で個別登録してください')
    return ref,raw,extraction_checked_ring(ref,raw)

def extraction_checked_ring(ref,raw):
    # Validate the real open edges without requiring a particular face winding.
    if not ref or ref.type!='MESH' or ref.mode!='OBJECT' or ref.data.shape_keys or any(m.show_viewport for m in ref.modifiers):
        raise ValueError('基準メッシュはObject Mode・未適用モディファイアなしで使用してください')
    d=json.loads(raw); mesh=ref.data; ids=d['ids']
    if not d['closed'] or len(ids)<3 or d['counts']!=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)]:
        raise ValueError('境界を再登録してください')
    for i,p in zip(ids,d['coords']):
        if (mesh.vertices[i].co-Vector(p)).length>1e-7: raise ValueError('境界形状が変更されました。再登録してください')
    # Winding is irrelevant for region selection, unlike seam/guide creation.
    pairs={tuple(sorted((a,b))) for a,b in zip(ids,ids[1:]+ids[:1])}
    le=np.empty(len(mesh.loops),dtype=np.int32); mesh.loops.foreach_get('edge_index',le)
    ev=np.empty(len(mesh.edges)*2,dtype=np.int32); mesh.edges.foreach_get('vertices',ev)
    counts=np.bincount(le,minlength=len(mesh.edges))
    # Only inspect edges touching the registered ring.
    ids_set=set(ids)
    found={tuple(sorted(map(int,e))) for e in ev.reshape(-1,2)[counts==1] if int(e[0]) in ids_set and int(e[1]) in ids_set}
    if not pairs.issubset(found): raise ValueError('開口境界が変更されました。再登録してください')
    return np.asarray([tuple(ref.matrix_world@mesh.vertices[i].co) for i in ids],dtype=np.float64)

def extraction_signature(s):
    ref=s.projection_source; ob=s.projection_target
    raw=s.extraction_rim_data if s.extraction_rim_ref==ref and s.extraction_rim_data else s.guide_boundary_data if s.guide_source==ref else ''
    if not ref or not ob or not raw: return ''
    import hashlib
    return hashlib.sha256(repr((raw,float(s.extraction_margin),tuple(v for row in ref.matrix_world for v in row),tuple(v for row in ob.matrix_world for v in row),len(ob.data.vertices),len(ob.data.edges),len(ob.data.polygons))).encode()).hexdigest()

def extraction_region_ready(s):
    ob=s.projection_target
    return bool(ob and s.extraction_region_target==ob and s.extraction_region_source==s.projection_source and s.extraction_region_signature and s.extraction_region_signature==extraction_signature(s) and ob.data.attributes.get('mrs_clip_allowed'))

def extraction_footprint(ring,ob,margin,conservative=False):
    origin=ring.mean(0)
    _,singular,axes=np.linalg.svd(ring-origin,full_matrices=False)
    if len(axes)<3 or singular[1]<max(1e-12,singular[0]*1e-9): raise ValueError('輪郭の面積が小さすぎます')
    poly=((ring-origin)@axes.T)[:,:2]
    lo=poly.min(0)-abs(margin); hi=poly.max(0)+abs(margin)
    step=max(float(np.max(hi-lo))/(1500 if conservative else 1024),1e-9)
    w,h=np.maximum(1,np.ceil((hi-lo)/step).astype(int)+2)
    grid=np.zeros((h,w),dtype=bool)
    pp=(poly-lo)/step
    nxt=np.roll(pp,-1,axis=0)
    for row in range(h):
        yy=row+.5
        crossing=(pp[:,1]>yy)!=(nxt[:,1]>yy)
        a,b=pp[crossing],nxt[crossing]
        cuts=np.sort(a[:,0]+(yy-a[:,1])*(b[:,0]-a[:,0])/(b[:,1]-a[:,1]))
        for left,right in zip(cuts[::2],cuts[1::2]):
            grid[row,max(0,int(np.ceil(left-.5))):min(w,int(np.ceil(right-.5)))]=True
    if conservative:
        # Mark every narrow rim segment as well as the polygon interior.
        # Half-cell sampling plus one-cell dilation is deliberately conservative:
        # a tiny strip or a boundary point must not become a deletion candidate.
        for a,b in zip(pp,nxt):
            n=max(1,int(np.ceil(np.max(np.abs(b-a))*2)))
            xy=np.floor(a+(b-a)*np.linspace(0.,1.,n+1)[:,None]).astype(np.int32)
            grid[np.clip(xy[:,1],0,h-1),np.clip(xy[:,0],0,w-1)]=True
    if margin or conservative:
        radius=min(1502 if conservative else 1024,int(np.ceil(abs(margin)/step))+(1 if conservative else 0))
        for axis in (0,1):
            g=grid if axis==0 else grid.T
            pad=np.pad(g,((radius,radius),(0,0)),constant_values=False)
            cs=np.vstack([np.zeros((1,pad.shape[1]),dtype=np.int32),np.cumsum(pad,axis=0,dtype=np.int32)])
            count=cs[2*radius+1:]-cs[:-(2*radius+1)]
            g=count>0 if margin>0 or conservative else count==2*radius+1
            grid=g if axis==0 else g.T
    mesh=ob.data
    coords=np.empty(len(mesh.vertices)*3,dtype=np.float32); mesh.vertices.foreach_get('co',coords)
    coords=coords.reshape(-1,3)
    matrix=np.asarray(ob.matrix_world,dtype=np.float64)
    allowed=np.zeros(len(coords),dtype=bool)
    # Chunked vectorized projection, without KDTree or per-vertex BVH.
    for i in range(0,len(coords),250000):
        q=((coords[i:i+250000]@matrix[:3,:3].T+matrix[:3,3]-origin)@axes[:2].T)
        ids=np.flatnonzero(np.all((q>=lo)&(q<=hi),axis=1))
        if not len(ids): continue
        pix=np.floor((q[ids]-lo)/step).astype(int)
        allowed[i+ids]=grid[np.clip(pix[:,1],0,h-1),np.clip(pix[:,0],0,w-1)]
    return allowed,coords

def extraction_faces_inside(mesh,allowed):
    # Keep faces touching the paintable region, including partial rim faces.
    # The final mask is still restricted to the actual allowed vertices.
    starts=np.empty(len(mesh.polygons),dtype=np.int32)
    corners=np.empty(len(mesh.loops),dtype=np.int32)
    mesh.polygons.foreach_get('loop_start',starts)
    mesh.loops.foreach_get('vertex_index',corners)
    inside=np.logical_or.reduceat(allowed[corners],starts) if len(starts) else np.zeros(0,dtype=bool)
    return inside,corners,starts

def extraction_snapshot(ob):
    mesh=ob.data
    coords=np.empty(len(mesh.vertices)*3,dtype=np.float32)
    mesh.vertices.foreach_get('co',coords)
    coords=coords.reshape(-1,3)
    mesh.calc_loop_triangles()
    tris=np.empty(len(mesh.loop_triangles)*3,dtype=np.int32)
    mesh.loop_triangles.foreach_get('vertices',tris)
    return coords,tris.reshape(-1,3),np.asarray(ob.matrix_world,dtype=np.float64)


def extraction_full_footprint_steps(ring,snapshot,margin):
    # Preserve the 1500-cell raster, signed lateral margin and depth-independent
    # footprint. Thin triangle crossings still get the exact separating-axis test.
    origin=ring.mean(0)
    _,singular,axes=np.linalg.svd(ring-origin,full_matrices=False)
    if len(axes)<3 or singular[1]<max(1e-12,singular[0]*1e-9):
        raise ValueError('輪郭の面積が小さすぎます')
    poly=((ring-origin)@axes.T)[:,:2]
    expand=max(0.,margin)
    lo=poly.min(0)-expand; hi=poly.max(0)+expand
    step=max(float(np.max(hi-lo))/1500,1e-9)
    lo=lo-2*step; hi=hi+2*step
    w,h=np.maximum(1,np.ceil((hi-lo)/step).astype(int)+1)
    grid=np.zeros((h,w),dtype=bool)
    pp=(poly-lo)/step; nxt=np.roll(pp,-1,axis=0)
    for row in range(h):
        if row%128==0: yield .08*row/max(h,1), "輪郭の塗りつぶし / Rasterizing"
        yy=row+.5
        crossing=(pp[:,1]>yy)!=(nxt[:,1]>yy)
        a,b=pp[crossing],nxt[crossing]
        cuts=np.sort(a[:,0]+(yy-a[:,1])*(b[:,0]-a[:,0])/(b[:,1]-a[:,1]))
        for left,right in zip(cuts[::2],cuts[1::2]):
            grid[row,max(0,int(np.ceil(left-.5))):min(w,int(np.ceil(right-.5)))]=True
    # Include the rim even when a narrow strip is smaller than one grid cell.
    for start in range(0,len(pp),256):
        a=pp[start:start+256]; b=nxt[start:start+256]
        sizes=np.maximum(1,np.ceil(np.max(np.abs(b-a),axis=1)*2).astype(np.int32))
        # Variable-length linspace sampling in one vectorized batch.
        lengths=sizes+1; ends=np.cumsum(lengths)
        owners=np.repeat(np.arange(len(a)),lengths)
        k=np.arange(ends[-1])-np.repeat(ends-lengths,lengths)
        pix=np.floor(a[owners]+(b-a)[owners]*(k/sizes[owners])[:,None]).astype(np.int32)
        grid[np.clip(pix[:,1],0,h-1),np.clip(pix[:,0],0,w-1)]=True
        yield .08+.04*min(start+256,len(pp))/len(pp), "細い輪郭を保護 / Protecting rim"
    radius=int(np.ceil(abs(margin)/step))
    radius=min(max(w,h)+1,radius)
    # Signed margin; one conservative cell at zero/positive margin.
    if margin>=0: radius+=1
    if radius:
        for axis in (0,1):
            g=grid if axis==0 else grid.T
            pad=np.pad(g,((radius,radius),(0,0)),constant_values=False)
            cs=np.vstack([np.zeros((1,pad.shape[1]),dtype=np.int32),np.cumsum(pad,axis=0,dtype=np.int32)])
            count=cs[2*radius+1:]-cs[:-(2*radius+1)]
            g=count>0 if margin>=0 else count==2*radius+1
            grid=g if axis==0 else g.T
    coords,tris,m=snapshot; n=len(coords)
    if not grid.any(): return np.zeros(n,dtype=bool)
    uv=np.empty((n,2),dtype=np.float64)
    allowed=np.zeros(n,dtype=bool)
    # Fuse projections into a single local-to-pixel transform (no per-hole
    # world-coordinate buffer and no multithreaded BLAS overhead for 2D dots).
    linear=(axes[:2]@m[:3,:3])/step
    offset=((m[:3,3]-origin)@axes[:2].T-lo)/step
    chunk=100000
    for i in range(0,n,chunk):
        q=np.einsum('ij,kj->ik',coords[i:i+chunk],linear,optimize=False)+offset
        uv[i:i+len(q)]=q
        ids=np.flatnonzero((q[:,0]>=0)&(q[:,0]<w)&(q[:,1]>=0)&(q[:,1]<h))
        pix=np.floor(q[ids]).astype(np.int32)
        allowed[i+ids]=grid[pix[:,1],pix[:,0]]
        yield .12+.38*min(i+chunk,n)/max(n,1), "頂点を投影 / Projecting vertices"
    # Cheap half-plane rejection before gathering each triangle's six doubles.
    code=((uv[:,0]<0).astype(np.uint8)|((uv[:,0]>=w).astype(np.uint8)<<1)|
          ((uv[:,1]<0).astype(np.uint8)<<2)|((uv[:,1]>=h).astype(np.uint8)<<3))
    integral=np.zeros((h+1,w+1),dtype=np.int32)
    integral[1:,1:]=np.cumsum(np.cumsum(grid,axis=0,dtype=np.int32),axis=1,dtype=np.int32)
    rescue=np.zeros(n,dtype=bool)
    for k in range(0,len(tris),50000):
        progress=.5+.49*k/max(1,len(tris))
        yield progress, "細い面の交差判定 / Checking thin faces"
        t=tris[k:k+50000]
        t=t[(np.bitwise_and.reduce(code[t],axis=1)==0)&~np.any(allowed[t],axis=1)]
        if not len(t): continue
        q=uv[t]; low=q.min(axis=1); high=q.max(axis=1)
        x0=np.floor(np.clip(low[:,0],0,w-1)).astype(np.int32)
        y0=np.floor(np.clip(low[:,1],0,h-1)).astype(np.int32)
        x1=np.floor(np.clip(high[:,0],0,w-1)).astype(np.int32)
        y1=np.floor(np.clip(high[:,1],0,h-1)).astype(np.int32)
        hit=integral[y1+1,x1+1]-integral[y0,x1+1]-integral[y1+1,x0]+integral[y0,x0]
        widths=x1-x0+1; heights=y1-y0+1; area=widths*heights
        # A nonempty rectangle is only a candidate: exact SAT below avoids
        # false positives when a clipped bounding box touches a corner.
        pending=np.flatnonzero(hit>0)
        small=pending[area[pending]<=64]
        for j0 in range(0,len(small),1024):
            j=small[j0:j0+1024]
            count=int(area[j].max()); z=np.arange(count)[None,:]
            cx=x0[j,None]+z%widths[j,None]; cy=y0[j,None]+z//widths[j,None]
            valid=(z<area[j,None])&grid[np.minimum(cy,h-1),cx]
            centers=np.stack((cx+.5,cy+.5),axis=-1)
            tri=q[j]; edge=np.roll(tri,-1,axis=1)-tri
            ax=np.stack((-edge[:,:,1],edge[:,:,0]),axis=-1)
            pr=np.einsum('bvi,bai->bva',tri,ax); lower=pr.min(1); upper=pr.max(1)
            half=.5*np.abs(ax).sum(2)
            pp=np.einsum('bci,bai->bca',centers,ax)
            found=np.any(valid&np.all((pp+half[:,None,:]>=lower[:,None,:]-1e-9)&
                                     (pp-half[:,None,:]<=upper[:,None,:]+1e-9),axis=2),axis=1)
            rescue[t[j[found]].ravel()]=True
            yield progress, "細い面の交差判定 / Checking thin faces"
        large=pending[area[pending]>64]
        for count,j in enumerate(large):
            if count%32==0: yield progress, "大きい面の交差判定 / Checking large faces"
            tri=q[j]; edge=np.roll(tri,-1,axis=0)-tri
            ax=np.column_stack((-edge[:,1],edge[:,0]))
            pr=tri@ax.T; lower=pr.min(0); upper=pr.max(0); half=.5*np.abs(ax).sum(1)
            for yy in range(y0[j],y1[j]+1,32):
                end=min(yy+32,y1[j]+1)
                ry,rx=np.nonzero(grid[yy:end,x0[j]:x1[j]+1])
                if not len(rx): continue
                centers=np.column_stack((rx+x0[j]+.5,ry+yy+.5))
                p=centers@ax.T
                if np.any(np.all((p+half>=lower-1e-9)&(p-half<=upper+1e-9),axis=1)):
                    rescue[t[j]]=True; break
    allowed |= rescue
    return allowed


def extraction_full_footprint(ring,ob,margin):
    # Synchronous compatibility entry point (tests and scripts).
    steps=extraction_full_footprint_steps(ring,extraction_snapshot(ob),margin)
    try:
        while True: next(steps)
    except StopIteration as end:
        return end.value

def extraction_invert_region(c,ob,allowed):
    # Exactly the result of inverting an empty mask inside the region.
    # Write the binary mask once, avoiding visibility/PBVH synchronization
    # issues from temporary hidden faces and nested Sculpt mode changes.
    mesh=ob.data
    if not allowed.any(): raise ValueError('指定領域に作業メッシュの面がありません')
    mask=mesh.attributes.get('.sculpt_mask')
    if mask and (mask.domain!='POINT' or mask.data_type!='FLOAT'):
        raise ValueError('マスク属性が不正です')
    if not mask: mask=mesh.attributes.new('.sculpt_mask','FLOAT','POINT')
    values=allowed.astype(np.float32)
    mask.data.foreach_set('value',values)
    mesh.update(); ob.update_tag()
    check=np.empty(len(values),dtype=np.float32); mask.data.foreach_get('value',check)
    if not np.array_equal(check,values): raise ValueError('塗りつぶしの結果を確認できません')
    return int(allowed.sum())


def extraction_clear_region(s,ob):
    mesh=ob.data
    if mesh.attributes.get('mrs_backup.hide_vert') or mesh.attributes.get('mrs_backup.hide_poly'): clip_restore(ob)
    for name in ('mrs_clip_allowed','mrs_distance_allowed','mrs_hole_input','mrs_outline_band'):
        attr=mesh.attributes.get(name)
        if attr: mesh.attributes.remove(attr)
    ob['mrs_clip_on']=False; ob['mrs_hole_mode']=False
    _mask_sessions.pop(ob.as_pointer(),None); _region_cache.clear()
    s.extraction_region_target=None; s.extraction_region_source=None; s.extraction_region_signature=''

def extraction_region_draw():
    c=bpy.context
    if not c.scene or not hasattr(c.scene,'mrs') or not c.area or c.area.type!='VIEW_3D': return
    s=c.scene.mrs; ob=s.projection_target
    try:
        if not ob or not ob.visible_get() or not s.show_mask_region or not extraction_region_ready(s): return
        if _region_cache.get('object')!=ob.as_pointer() or _region_cache.get('signature')!=s.extraction_region_signature: return
        batch=_region_cache.get('batch')
        if not batch: return
        shader=_region_cache['shader']
        gpu.state.blend_set('ALPHA'); gpu.state.depth_test_set('LESS_EQUAL'); gpu.state.depth_mask_set(False)
        gpu.matrix.push()
        try:
            gpu.matrix.multiply_matrix(ob.matrix_world)
            shader.bind(); shader.uniform_float('color',(1,.35,.03,.45)); batch.draw(shader)
        finally:
            gpu.matrix.pop(); gpu.state.depth_mask_set(True); gpu.state.depth_test_set('NONE'); gpu.state.blend_set('NONE')
    except (ReferenceError,RuntimeError): pass

class MRS_OT_extraction_pick_rim(bpy.types.Operator):
    bl_idname='mrs.extraction_pick_rim'
    bl_label='Pick displayed rim / 表示中の穴を選択'
    bl_description='推定面・個別境界線カーブ用にオレンジの輪郭を1つ選ぶ。面抽出には不要。編集モード不要'
    bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        s=c.scene.mrs; ref=s.guide_source or s.projection_source
        if not c.area or c.area.type!='VIEW_3D' or not ref or projection_preview.get('ref')!=ref or not projection_preview.get('loops'):
            self.report({'ERROR'},'先に基準メッシュの境界を取得・表示してください'); return {'CANCELLED'}
        self.ref=ref; self.area=c.area; self.region=next(r for r in c.area.regions if r.type=='WINDOW'); self.rv=c.space_data.region_3d
        self.area.header_text_set('オレンジの穴輪郭をクリック / Esc: 中止')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def modal(self,c,e):
        if e.type=='ESC':
            self.area.header_text_set(None); return {'CANCELLED'}
        if e.type!='LEFTMOUSE' or e.value!='PRESS': return {'PASS_THROUGH'}
        xy=Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
        if not (0<=xy.x<self.region.width and 0<=xy.y<self.region.height): return {'PASS_THROUGH'}
        ref=self.ref; s=c.scene.mrs
        try:
            mesh=ref.data; counts=(len(mesh.vertices),len(mesh.edges),len(mesh.polygons))
            if projection_preview.get('ref')!=ref or projection_preview.get('counts')!=counts or (s.guide_source or s.projection_source)!=ref: raise ValueError('境界を再取得してください')
            best=None; score=12.0
            for loop in projection_preview['loops']:
                pts=[vu.location_3d_to_region_2d(self.region,self.rv,ref.matrix_world@mesh.vertices[i].co) for i in loop]
                for a,b in zip(pts,pts[1:]+pts[:1]):
                    if a is None or b is None: continue
                    d=b-a; t=max(0.,min(1.,(xy-a).dot(d)/d.length_squared)) if d.length_squared else 0.
                    dist=(xy-(a+d*t)).length
                    if dist<score: score=dist; best=loop
            if best is None:
                self.report({'INFO'},'穴の輪郭線の近くをクリックしてください'); return {'RUNNING_MODAL'}
            raw=json.dumps(dict(ids=best,closed=True,coords=[list(mesh.vertices[i].co) for i in best],counts=list(counts)))
            if s.guide_source!=ref: s.guide_source=ref
            s.guide_boundary_data=raw; s.guide_dirty=True
            s.extraction_rim_ref=ref; s.extraction_rim_data=raw
            points=[ref.matrix_world@mesh.vertices[i].co for i in best]
            projection_preview['selected_batch']=batch_for_shader(gpu.shader.from_builtin('UNIFORM_COLOR'),'LINE_STRIP',{'pos':points+[points[0]]})
            self.report({'INFO'},f'共通の穴を選択: {len(best)} 頂点')
            self.area.header_text_set(None); self.area.tag_redraw(); return {'FINISHED'}
        except Exception as ex:
            self.area.header_text_set(None); self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_extraction_activate(bpy.types.Operator):
    bl_idname='mrs.extraction_activate'
    bl_label='Activate working mesh / 作業メッシュをアクティブにする'
    bl_description='指定作業メッシュをアクティブにしてSculpt Modeへ切り替える。形状やマスクは変更しない'
    bl_options={'INTERNAL'}
    def execute(self,c):
        s=c.scene.mrs; ob=s.projection_target
        if not ob or ob==s.projection_source or ob.type!='MESH' or not c.view_layer.objects.get(ob.name):
            self.report({'ERROR'},'別々の基準メッシュ・作業メッシュを指定してください'); return {'CANCELLED'}
        try:
            if c.object==ob and ob.mode=='SCULPT': return {'FINISHED'}
            if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
            ob.hide_set(False)
            if not ob.visible_get(): raise ValueError('作業メッシュのコレクションを表示してください')
            for item in c.selected_objects: item.select_set(False)
            ob.select_set(True); c.view_layer.objects.active=ob
            bpy.ops.object.mode_set(mode='SCULPT')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

def extraction_setup_reference(s):
    return s.guide_source or s.projection_source

def extraction_auto_rims(ref):
    if not ref or ref.type!='MESH' or ref.mode!='OBJECT' or ref.data.shape_keys or any(m.show_viewport for m in ref.modifiers):
        raise ValueError('基準メッシュはObject Mode・未適用モディファイアなしで使用してください')
    mesh=ref.data
    loops=boundary_loops(mesh)
    if not loops: raise ValueError('基準メッシュに閉じた穴の境界がありません')
    entries=[]; rings=[]; skipped=0
    for ids in loops:
        ring=np.asarray([tuple(ref.matrix_world@mesh.vertices[i].co) for i in ids],dtype=np.float64)
        if not np.isfinite(ring).all(): raise ValueError('境界座標が不正です')
        singular=np.linalg.svd(ring-ring.mean(0),compute_uv=False)
        if len(singular)<3 or singular[1]<max(1e-12,singular[0]*1e-9):
            skipped+=1; continue
        entries.append(dict(ids=ids,coords=[list(mesh.vertices[i].co) for i in ids]))
        rings.append(ring)
    if not rings: raise ValueError('面積のある閉じた穴の境界がありません')
    raw=json.dumps(dict(auto=True,counts=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)],loops=entries))
    return raw,rings,skipped

def extraction_checked_rings(ref,raw):
    d=json.loads(raw)
    if not d.get('auto'): return [extraction_checked_ring(ref,raw)]
    if not ref or ref.type!='MESH' or ref.mode!='OBJECT' or ref.data.shape_keys or any(m.show_viewport for m in ref.modifiers):
        raise ValueError('基準メッシュはObject Mode・未適用モディファイアなしで使用してください')
    mesh=ref.data
    if d['counts']!=[len(mesh.vertices),len(mesh.edges),len(mesh.polygons)]:
        raise ValueError('基準メッシュが変更されました。面抽出をやり直してください')
    current={frozenset(ids) for ids in boundary_loops(mesh)}
    rings=[]
    for entry in d['loops']:
        ids=entry['ids']; coords=entry['coords']
        if len(ids)!=len(coords) or frozenset(ids) not in current or any((mesh.vertices[i].co-Vector(p)).length>1e-7 for i,p in zip(ids,coords)):
            raise ValueError('基準メッシュの境界が変更されました。面抽出をやり直してください')
        rings.append(np.asarray([tuple(ref.matrix_world@mesh.vertices[i].co) for i in ids],dtype=np.float64))
    if not rings: raise ValueError('抽出時の穴情報がありません')
    return rings

class MRS_OT_extraction_region(bpy.types.Operator):
    bl_idname='mrs.extraction_region'
    bl_label='Specify region and fill / 領域指定して塗りつぶし'
    bl_description='閉じた穴を全て自動検出して一括塗り。領域範囲は横方向の余白のみ、強度100%。細い領域を横切る面も拾います。既存マスクは置き換えます'
    bl_options={'UNDO'}
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ob=s.projection_target
        ref=extraction_setup_reference(s)
        if not ref:
            self.report({'ERROR'},'基準メッシュを指定してください'); return {'CANCELLED'}
        if not ob or ob==ref or ob.type!='MESH' or ob.data.users>1 or not c.view_layer.objects.get(ob.name):
            self.report({'ERROR'},'別の単独作業メッシュを指定してください'); return {'CANCELLED'}
        if ref.type!='MESH' or ref.mode!='OBJECT':
            self.report({'ERROR'},'基準メッシュをObject Modeにしてください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
        if any(m.show_viewport for m in ob.modifiers) or ob.data.shape_keys or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'未適用モディファイア・シェイプキー・Dyntopoのない作業メッシュを使用してください'); return {'CANCELLED'}
        was_sculpt=ob.mode=='SCULPT'; applied=False
        try:
            yield 1,"穴の境界を検出 / Detecting holes"
            raw,rings,skipped=extraction_auto_rims(ref)
            s.projection_source=ref
            yield 3,"作業メッシュを準備 / Preparing mesh"
            # Do not build Sculpt PBVH just to immediately leave Sculpt mode.
            if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
            ob.hide_set(False)
            if not ob.visible_get(): raise ValueError('作業メッシュのコレクションを表示してください')
            for item in c.selected_objects: item.select_set(False)
            ob.select_set(True); c.view_layer.objects.active=ob
            if ob.use_dynamic_topology_sculpting: raise ValueError('DyntopoをOFFにしてください')
            # Compute the region once. No preview batch or separate build button.
            allowed=np.zeros(len(ob.data.vertices),dtype=bool)
            yield 5,"頂点・三角面を一括取得 / Reading mesh once"
            snapshot=extraction_snapshot(ob); margin=float(s.extraction_margin)
            for i,ring in enumerate(rings):
                steps=extraction_full_footprint_steps(ring,snapshot,margin)
                while True:
                    try: fraction,stage=next(steps)
                    except StopIteration as done:
                        allowed |= done.value; break
                    yield 7+88*(i+fraction)/len(rings), f'{i+1}/{len(rings)} 穴 | {stage}'
            del snapshot
            yield 96,"マスクを反映 / Applying mask"
            if not allowed.any(): raise ValueError('指定領域に作業メッシュの頂点がありません')
            count=extraction_invert_region(c,ob,allowed); applied=True
            extraction_clear_region(s,ob)
            s.extraction_batch_ref=ref; s.extraction_batch_data=raw
            s.extraction_filled_target=ob
            ob.data.update(); ob.update_tag()
            if c.space_data and c.space_data.type=='VIEW_3D':
                overlay=c.space_data.overlay
                if hasattr(overlay,'show_sculpt_mask'): overlay.show_sculpt_mask=True
            self.report({'WARNING'} if skipped else {'INFO'},f'塗りつぶし完了: {len(rings)} 穴 / {count} 頂点'+(f' / 面積のない境界 {skipped} 個を除外' if skipped else ''))
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if (was_sculpt or applied) and c.object==ob and ob.mode=='OBJECT':
                bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

_NUMERIC_HINTS={"provenance_tolerance":"大きい＝一致増／小さい＝微差検出","provenance_match":"大きい＝遠い最終面も対応","provenance_tie":"大きい＝由来不明が増える","provenance_normal":"大きい＝角度差を許容（度）","guide_rings":"増やす＝広い周辺形状を参照","guide_resolution":"増やす＝細かい面・処理増","guide_alpha":"大きい＝濃く表示・形状不変","guide_tolerance":"大きい＝近傍帯が広がる","guide_reach":"大きい＝遠い面も対応・裏面注意","extract_overlap_steps":"増やす＝重なり幅増（段数）","hole_match":"大きい＝遠い作業メッシュも対応","hole_margin":"大きい＝作業メッシュ辺に沿う余白増","hole_depth":"大きい＝遠い対応を許容","purge_boundary":"大きい＝穴の外側の保護幅を拡大","overlap_distance":"大きい＝投影マスク増／反転後は減","base_mask_steps":"増やす＝1回の拡縮範囲増","boundary_width":"大きい＝太い線・生成時反映","bridge_smooth":"増やす＝新規接合部を平滑化","bridge_spacing":"小さい＝細かい三角面","debris_faces":"増やす＝除去候補が増える","debris_area":"増やす＝除去候補が増える","projection_margin_world":"正＝拡大／負＝縮小","projection_search":"旧設定・現在未使用","projection_depth":"旧設定・現在未使用","max_depth":"旧設定・現在未使用","max_lateral":"旧設定・現在未使用"}
def mesh_field(layout,s,key,label):
    col=layout.column(align=True)
    col.label(text=label)
    col.prop(s,key,text='')
    return col

def ui_lines(layout,*lines):
    col=layout.column(align=True)
    for line in lines: col.label(text=line)

def numeric_help(layout,s,key):
    if s.show_numeric_help and s.language=='JA' and key in _NUMERIC_HINTS:
        layout.label(text=_NUMERIC_HINTS[key])


def draw_extraction_workflow(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    ref=extraction_setup_reference(s)
    if not ref:
        mesh_field(box,s,'guide_source',tr('Reference mesh','基準メッシュ'))
    else:
        box.label(text=tr('Reference: ','基準: ')+ref.name)
    box.label(text=tr('Automatically detect all holes','全穴を自動検出'),icon='INFO')
    mesh_field(box,s,'projection_target',tr('Working mesh','作業メッシュ選択'))
    box.separator()
    box.prop(s,'extraction_margin',text=tr('Region margin','領域範囲'))
    if s.show_numeric_help and ja: box.label(text='横幅のみ・塗りつぶし100%')
    ob=s.projection_target
    row=box.row(); row.scale_y=1.4
    row.enabled=bool(ref and ob and ob!=ref and ob.type=='MESH')
    row.operator('mrs.extraction_region',text=tr('Specify region and fill','領域指定して塗りつぶし'))
    box.separator()
    if ob and s.extraction_filled_target==ob:
        box.label(text=tr('Edit mask if needed','必要なら手塗りで調整'))
    row=box.row(); row.scale_y=1.4
    row.enabled=bool(ob and ref and s.extraction_batch_ref==ref and s.extraction_batch_data and s.extraction_filled_target==ob and c.object==ob and ob.mode in {'OBJECT','SCULPT'})
    op=row.operator('mrs.extract_mask',text=tr('Extract surface','面取り出し')); op.masked=True; op.simple=True


CLEANUP_STEPS=(
    ('Choose meshes','メッシュの指定'),
    ('Find redundant surfaces','ゴミ判定'),
    ('Adjust keep mask','マスク調整'),
    ('Review result','結果確認'),
    ('Output cleaned mesh','ゴミ取り出力'),
)

def cleanup_protection_raw(s,ref,ob):
    if ob:
        raw=ob.get('mrs_cleanup_rim')
        if raw:
            if ob.get('mrs_cleanup_reference')!=ref:
                raise ValueError('抽出時の基準メッシュを指定してください')
            return raw
    # Standalone cleanup also works without an explicitly selected hole.
    return extraction_auto_rims(ref)[0]

def cleanup_protection_rings(s,ref,ob):
    return extraction_checked_rings(ref,cleanup_protection_raw(s,ref,ob))

def cleanup_is_ready(s):
    return bool(s.cleanup_ready and s.cleanup_target and s.cleanup_source and
                s.cleanup_ready_target==s.cleanup_target and s.cleanup_ready_source==s.cleanup_source)

def cleanup_panel_changed(s,c):
    # Opening or closing the panel must not reset the current step.
    if s.cleanup_active and not s.cleanup_source and s.projection_source:
        s.cleanup_source=s.projection_source
    if c and c.area: c.area.tag_redraw()


class MRS_OT_cleanup_nav(bpy.types.Operator):
    bl_idname='mrs.cleanup_nav'
    bl_description="ゴミ取りパネルのステップを移動・先頭に戻す・終了します。処理の実行やUndoはしません。"
    bl_label='Cleanup workflow navigation'
    bl_options={'INTERNAL'}
    action: EnumProperty(items=[(k,k,'') for k in ('PREV','NEXT','RESET','CLOSE')])
    def execute(self,c):
        s=c.scene.mrs
        if self.action=='PREV': s.cleanup_step=max(0,s.cleanup_step-1)
        elif self.action=='NEXT': s.cleanup_step=min(len(CLEANUP_STEPS)-1,s.cleanup_step+1)
        elif self.action=='RESET': s.cleanup_step=0
        else: s.cleanup_active=False
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

class MRS_OT_cleanup_activate(bpy.types.Operator):
    bl_idname='mrs.cleanup_activate'
    bl_description="指定した抽出済み作業メッシュをアクティブにし、Sculpt Modeに切り替えます。"
    bl_label='Activate extracted mesh / 抽出メッシュを作業対象にする'
    bl_options={'INTERNAL'}
    def execute(self,c):
        ob=c.scene.mrs.cleanup_target
        if not ob or ob.type!='MESH' or ob==c.scene.mrs.cleanup_source or not c.view_layer.objects.get(ob.name):
            self.report({'ERROR'},'別々のメッシュを指定してください'); return {'CANCELLED'}
        try:
            if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
            ob.hide_set(False)
            if not ob.visible_get(): raise ValueError('作業メッシュのコレクションを表示してください')
            for item in c.selected_objects: item.select_set(False)
            ob.select_set(True); c.view_layer.objects.active=ob
            bpy.ops.object.mode_set(mode='SCULPT')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

def draw_cleanup_workflow(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    step=max(0,min(s.cleanup_step,len(CLEANUP_STEPS)-1))
    box.label(text=f'{step+1} / {len(CLEANUP_STEPS)}  '+CLEANUP_STEPS[step][int(ja)])
    body=box.column(align=False)
    if step==0:
        mesh_field(body,s,'cleanup_source',tr('Reference mesh','基準メッシュ'))
        mesh_field(body,s,'cleanup_target',tr('Working mesh (extracted)','抽出済み作業メッシュ'))
        body.operator('mrs.cleanup_activate',text=tr('Activate extracted mesh','作業メッシュを選択'))
        body.label(text=tr('Use a separate extracted mesh; Dyntopo OFF','DyntopoはOFF'))
    elif step==1:
        body.prop(s,'purge_boundary',text=tr('Protect boundary width','境界保護幅'))
        numeric_help(body,s,'purge_boundary')
        body.prop(s,'cleanup_protect_normals',text=tr('Protect opposite-facing walls','逆向きの面を保護'))
        if not s.cleanup_protect_normals:
            body.label(text=tr('Check inner walls before output','内壁の誤除去に注意'),icon='ERROR')
        body.label(text=tr('Hole interior always protected','穴の内部は無条件で保護'))
        body.label(text=tr('Test only outside the hole','穴の外側だけゴミ判定'))
        row=body.row(); row.scale_y=1.4
        row.operator('mrs.purge_overlap',text=tr('Find debris outside hole','穴の外側をゴミ判定')).cleanup=True
        body.label(text=tr('Sculpt Mode after calculation; Esc cancels','完了後スカルプトへ／Esc：中断'))
        if cleanup_is_ready(s): body.label(text=tr('Keep mask available','残すマスクあり'),icon='CHECKMARK')
    elif step==2:
        body.prop(s,'base_mask_steps',text=tr('Mask adjustment steps','拡縮の段数'))
        numeric_help(body,s,'base_mask_steps')
        row=body.row(align=True)
        for action,en,jp in (('GROW','Grow keep mask','拡大'),('SHRINK','Shrink keep mask','縮小')):
            op=row.operator('mrs.native_mask_adjust',text=tr(en,jp)); op.action=action; op.cleanup=True
        op=body.operator('mrs.review_mask',text=tr('Show all','全表示')); op.action='SHOW'; op.cleanup=True
        body.label(text=tr('Masked = keep; standard Mask brush works','黒＝残す面'))
        op=body.operator('mrs.native_mask_adjust',text=tr('Invert mask','選択反転')); op.action='INVERT'; op.cleanup=True
        row=body.row(); row.enabled=c.object==s.cleanup_target
        row.operator('mrs.clear_mask',text=tr('Clear mask','選択全解除')).use_target=False
    elif step==3:
        for action,en,jp in (('MASKED','Show kept faces','残す面だけ表示'),('UNMASKED','Show removal faces','消す面だけ表示'),('SHOW','Show all','全表示')):
            op=body.operator('mrs.review_mask',text=tr(en,jp)); op.action=action; op.cleanup=True
        body.label(text=tr('Only faces with no masked vertex are removed','全頂点が非マスクの面だけ除去'))
    else:
        row=body.row(); row.scale_y=1.5
        op=row.operator('mrs.extract_mask',text=tr('Output cleaned mesh','ゴミ取り結果を出力')); op.masked=True; op.cleanup=True
        op=body.operator('mrs.review_mask',text=tr('Show all','全表示')); op.action='SHOW'; op.cleanup=True
        body.label(text=tr('New _Clean object; input geometry kept','別メッシュ出力・元形状保持'))
    if step>=2 and not cleanup_is_ready(s):
        body.enabled=False
        box.label(text=tr('Generate the keep mask first','先にゴミ判定を実行'),icon='ERROR')
    box.separator()
    row=box.row(align=True)
    back=row.row(align=True); back.enabled=step>0
    back.operator('mrs.cleanup_nav',text=tr('Back','戻る'),icon='TRIA_LEFT').action='PREV'
    if step<len(CLEANUP_STEPS)-1:
        forward=row.row(align=True)
        forward.enabled=(bool(s.cleanup_source and s.cleanup_target and s.cleanup_source!=s.cleanup_target) if step==0 else cleanup_is_ready(s))
        forward.operator('mrs.cleanup_nav',text=tr('Next','次へ'),icon='TRIA_RIGHT').action='NEXT'
    box.operator('mrs.cleanup_nav',text=tr('Return to first step','最初に戻る'),icon='LOOP_BACK').action='RESET'

# Estimated surface guide: a local height-field fit, not a measured replacement.
# Actual guide object is hidden/unselectable; a GPU overlay shows it in Solid/Sculpt.
_guide_handler=None
_guide_cache={}
def guide_clear_cache(*args):
    _guide_cache.clear()
    _region_cache.clear()

def guide_owned(ob):
    return bool(ob and ob.type=='MESH' and ob.get('mrs_surface_guide')==1)

def guide_draw():
    extraction_region_draw()
    c=bpy.context
    if not c.scene or not hasattr(c.scene,'mrs') or not c.area or c.area.type!='VIEW_3D': return
    s=c.scene.mrs; ob=s.guide_object
    if not s.guide_visible or not guide_owned(ob): return
    if not c.view_layer or not c.view_layer.objects.get(ob.name): return
    try:
        m=ob.data
        key=(m.as_pointer(),len(m.vertices),len(m.polygons),tuple(v for row in ob.matrix_world for v in row))
        if _guide_cache.get('key')!=key:
            m.calc_loop_triangles()
            coords=[ob.matrix_world@v.co for v in m.vertices]
            tris=[tuple(t.vertices) for t in m.loop_triangles]
            if not tris: return
            shader=gpu.shader.from_builtin('UNIFORM_COLOR')
            patch=batch_for_shader(shader,'TRIS',{'pos':coords},indices=tris)
            wire=batch_for_shader(shader,'LINES',{'pos':coords},indices=[tuple(e.vertices) for e in m.edges])
            _guide_cache.update(key=key,shader=shader,patch=patch,wire=wire)
        sh=_guide_cache['shader']
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE' if s.guide_xray else 'LESS_EQUAL')
        gpu.state.depth_mask_set(False)
        try:
            sh.bind(); sh.uniform_float('color',(*s.guide_color,s.guide_alpha)); _guide_cache['patch'].draw(sh)
            if s.guide_wire:
                sh.uniform_float('color',(*s.guide_color,min(1.,s.guide_alpha+.4))); _guide_cache['wire'].draw(sh)
        finally:
            gpu.state.depth_mask_set(True); gpu.state.blend_set('NONE'); gpu.state.depth_test_set('NONE')
    except (ReferenceError,RuntimeError,ValueError): guide_clear_cache()

def guide_redraw(c):
    for win in c.window_manager.windows:
        for area in win.screen.areas:
            if area.type=='VIEW_3D': area.tag_redraw()

def boundary_read_selected(ref,raw,require_winding=True):
    # Common click selection has arbitrary loop direction. For the guide only,
    # align it to existing face winding; curve geometry needs no winding.
    try:
        return bridge_read(ref,raw)
    except ValueError as ex:
        if 'Face winding changed' not in str(ex): raise
    data=json.loads(raw)
    data['ids'].reverse(); data['coords'].reverse()
    try:
        return bridge_read(ref,json.dumps(data))
    except ValueError as ex:
        if require_winding or 'Face winding changed' not in str(ex): raise
    ids=data['ids']
    if ref.matrix_world.to_3x3().determinant()<0: ids=list(reversed(ids))
    return ids,data['closed'],[ref.matrix_world@ref.data.vertices[i].co for i in ids]

def guide_fit(ref,raw,rings,resolution,return_rim=False):
    from mathutils.geometry import delaunay_2d_cdt
    ids,closed,pts=boundary_read_selected(ref,raw)
    if not closed or len(ids)<3: raise ValueError('閉じた境界を1つ登録してください')
    if len(ids)>30000: raise ValueError('境界が長すぎます（30000頂点まで）')
    # Opposite to the existing face winding, so the guide normal follows the exterior.
    ids=list(reversed(ids)); pts=list(reversed(pts))
    rim=np.asarray(pts,dtype=np.float64)
    origin=rim.mean(axis=0); centered=rim-origin
    scale=float(np.max(np.linalg.norm(centered,axis=1)))
    if scale<=1e-10: raise ValueError('境界が小さすぎます')
    unit=centered/scale
    _,sing,vh=np.linalg.svd(unit,full_matrices=False)
    area_vector=np.cross(unit,np.roll(unit,-1,axis=0)).sum(axis=0)
    if sing[1]<1e-6 or np.linalg.norm(area_vector)<1e-8: raise ValueError('境界を局所平面へ投影できません')
    axis=vh[2].copy()
    if axis@area_vector<0: axis=-axis
    u=vh[0]; v=np.cross(axis,u)
    frame=np.column_stack((u,v,axis))
    rim3=unit@frame; xy=rim3[:,:2]
    # Collect topological rings from the 基準メッシュ surface, not arbitrary nearby inner walls.
    mesh=ref.data
    edges=np.empty(len(mesh.edges)*2,dtype=np.int32); mesh.edges.foreach_get('vertices',edges)
    edges=edges.reshape(-1,2)
    seen=np.zeros(len(mesh.vertices),dtype=bool); seen[ids]=True
    front=seen.copy()
    for _ in range(rings):
        hit0=front[edges[:,0]]; hit1=front[edges[:,1]]
        nxt=np.unique(np.concatenate((edges[hit0,1],edges[hit1,0])))
        nxt=nxt[~seen[nxt]]
        if not len(nxt): break
        front.fill(False); front[nxt]=True; seen[nxt]=True
    sample_ids=np.flatnonzero(seen)
    if len(sample_ids)>40000: sample_ids=sample_ids[np.linspace(0,len(sample_ids)-1,40000,dtype=int)]
    sample=np.asarray([ref.matrix_world@mesh.vertices[int(i)].co for i in sample_ids],dtype=np.float64)
    sample=((sample-origin)/scale)@frame
    def design(p,quad):
        x,y=p[:,0],p[:,1]
        cols=[np.ones(len(p)),x,y]
        if quad: cols.extend((x*x,x*y,y*y))
        return np.column_stack(cols)
    # Robust least squares; plane fallback if there is not enough surrounding data.
    quad=True
    A=design(sample,True)
    if len(sample)<6 or np.linalg.matrix_rank(A)<6 or np.linalg.cond(A)>1e7:
        quad=False; A=design(sample,False)
    if np.linalg.matrix_rank(A)<3: raise ValueError('周囲の実測面が不足しています')
    z=sample[:,2]; weights=np.ones(len(z))
    for _ in range(5):
        root=np.sqrt(weights); coeff=np.linalg.lstsq(A*root[:,None],z*root,rcond=None)[0]
        res=z-A@coeff; sigma=max(1e-6,1.4826*np.median(np.abs(res-np.median(res))))
        weights=np.minimum(1.,1.5*sigma/np.maximum(np.abs(res),1e-12))
    # Constrained Delaunay triangulation: exact rim plus a regular interior sampling.
    # The face constraint restricts output to the projected polygon.
    lo=xy.min(axis=0); hi=xy.max(axis=0); spacing=float(max(hi-lo))/resolution
    if spacing<1e-9: raise ValueError('境界の投影が小さすぎます')
    inputs=[Vector(tuple(p)) for p in xy]
    for x in np.arange(lo[0]+spacing*.5,hi[0],spacing):
        for y in np.arange(lo[1]+spacing*.5,hi[1],spacing):
            inputs.append(Vector((float(x),float(y))))
    nr=len(xy)
    vs,es,fs,orig_v,orig_e,orig_f=delaunay_2d_cdt(inputs,[],[list(range(nr))],1,1e-8,True)
    faces=[tuple(f) for f,parents in zip(fs,orig_f) if len(f)==3 and 0 in parents]
    if not faces: raise ValueError('穴の内部を三角形化できません')
    # Reject folds/self-intersections/merged rim vertices rather than silently invent a shape.
    rim_map={}
    for i,parents in enumerate(orig_v):
        keys=[k for k in parents if k<nr]
        if len(keys)>1: raise ValueError('境界の投影が重なっています。より局所的な穴を使用してください')
        if keys: rim_map[keys[0]]=i
    if len(rim_map)!=nr: raise ValueError('投影境界を維持できません')
    counts={}
    for f in faces:
        for x,y in zip(f,f[1:]+f[:1]):
            k=tuple(sorted((x,y))); counts[k]=counts.get(k,0)+1
    expected={tuple(sorted((rim_map[i],rim_map[(i+1)%nr]))) for i in range(nr)}
    if {k for k,n in counts.items() if n==1}!=expected or any(n>2 for n in counts.values()):
        raise ValueError('穴が折れ曲がっているか投影が交差しています')
    used=sorted({i for f in faces for i in f}); remap={k:i for i,k in enumerate(used)}
    xy_out=np.asarray([vs[i] for i in used],dtype=np.float64)
    faces=[tuple(remap[k] for k in f) for f in faces]
    fixed=np.zeros(len(used),dtype=bool); residual=np.zeros(len(used),dtype=np.float64)
    zfit=design(xy_out,quad)@coeff
    for i,k in rim_map.items():
        j=remap[k]; fixed[j]=True; xy_out[j]=xy[i]; residual[j]=rim3[i,2]-zfit[j]
    # Harmonic correction propagates rim height residuals without moving the rim.
    # Inverse projected edge length weights; interior is still a smooth approximate fit.
    zfit=design(xy_out,quad)@coeff
    for i,k in rim_map.items(): residual[remap[k]]=rim3[i,2]-zfit[remap[k]]
    edge_set={tuple(sorted((x,y))) for f in faces for x,y in zip(f,f[1:]+f[:1])}
    ee=np.asarray(list(edge_set),dtype=np.int32); a,b=ee[:,0],ee[:,1]
    ix=np.concatenate((a,b)); jx=np.concatenate((b,a))
    w=1./np.maximum(np.linalg.norm(xy_out[ix]-xy_out[jx],axis=1),1e-8)
    total=np.bincount(ix,weights=w,minlength=len(used))
    free=~fixed
    for _ in range(350):
        avg=np.bincount(ix,weights=w*residual[jx],minlength=len(used))/np.maximum(total,1e-12)
        change=float(np.max(np.abs(avg[free]-residual[free]))) if free.any() else 0.
        residual[free]=avg[free]
        if change<1e-7: break
    local=np.column_stack((xy_out,zfit+residual))
    world=(local@frame.T)*scale+origin
    for i,k in rim_map.items(): world[remap[k]]=rim[i]
    if not np.isfinite(world).all(): raise ValueError('推定曲面が不正です')
    oriented=[]
    for f in faces:
        x,y,z=xy_out[list(f)]; ab=y-x; ac=z-x
        if ab[0]*ac[1]-ab[1]*ac[0]<0: f=(f[0],f[2],f[1])
        oriented.append(f)
    if return_rim:
        return world.tolist(),oriented,axis.tolist(),quad,ids,[remap[rim_map[i]] for i in range(nr)]
    return world.tolist(),oriented,axis.tolist(),quad

class MRS_OT_guide_capture(bpy.types.Operator):
    bl_idname='mrs.guide_capture'
    bl_description="基準メッシュの編集モードで選択した1つの閉じた境界を推定面用に登録します。"
    bl_label='Register guide hole / 推定する穴を登録'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        import bmesh
        s=c.scene.mrs; ob=c.object
        if not ob or ob.type!='MESH' or ob.mode!='EDIT' or guide_owned(ob):
            self.report({'ERROR'},'基準メッシュを編集モードにして境界辺を選択してください'); return {'CANCELLED'}
        if s.guide_target==ob:
            self.report({'ERROR'},'作業メッシュではなく基準メッシュの境界を選んでください'); return {'CANCELLED'}
        try:
            bm=bmesh.from_edit_mesh(ob.data)
            edges=[e for e in bm.edges if e.select and not e.hide]
            if not edges: raise ValueError('境界辺を選択してください')
            data=bridge_chain_data(ob,edges)
            if not data['closed']: raise ValueError('閉じた穴の境界を1つ選択してください')
            s.guide_source=ob; s.guide_boundary_data=json.dumps(data); s.guide_dirty=True
            self.report({'INFO'},f'境界登録: {len(data["ids"])} 頂点')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_guide_build(bpy.types.Operator):
    bl_idname='mrs.guide_build'
    bl_description="登録した穴の周囲の実測点から二次曲面を近似し、境界を固定した別ガイドを生成します。実測面は変更しません。大穴では推定誤差に注意。"
    bl_label='Generate estimated guide / 推定面を生成'
    bl_options={'REGISTER','UNDO'}
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ref=s.guide_source; mesh=None; ob=None
        if c.mode!='OBJECT':
            self.report({'ERROR'},'オブジェクトモードに戻ってください'); return {'CANCELLED'}
        if not ref or guide_owned(ref) or not s.guide_boundary_data:
            self.report({'ERROR'},'先に基準メッシュの穴を登録してください'); return {'CANCELLED'}
        try:
            yield 2,"推定面を計算 / Fitting guide"
            coords,faces,axis,quad=guide_fit(ref,s.guide_boundary_data,s.guide_rings,s.guide_resolution)
            yield 85,'ガイドを保存 / Writing guide'
            mesh=bpy.data.meshes.new('MRS Surface Guide')
            mesh.from_pydata(coords,[],faces); mesh.update()
            if mesh.validate(verbose=False): raise ValueError('不正な推定面を検出しました')
            ob=bpy.data.objects.new('MRS Surface Guide',mesh)
            ob['mrs_surface_guide']=1; ob['mrs_guide_axis']=axis
            c.collection.objects.link(ob); ob.hide_render=True; ob.hide_select=True; ob.hide_set(True)
            old=s.guide_object; s.guide_object=ob; s.guide_visible=True; s.guide_dirty=False
            if guide_owned(old):
                oldmesh=old.data; bpy.data.objects.remove(old,do_unlink=True)
                if not oldmesh.users: bpy.data.meshes.remove(oldmesh)
            guide_clear_cache(); guide_redraw(c)
            self.report({'INFO'},f'推定面: {len(faces)} 三角面 / '+('Quadratic' if quad else 'Plane fallback'))
            return {'FINISHED'}
        except Exception as ex:
            if ob and s.guide_object!=ob: bpy.data.objects.remove(ob,do_unlink=True)
            if mesh and not mesh.users: bpy.data.meshes.remove(mesh)
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_guide_delete(bpy.types.Operator):
    bl_idname='mrs.guide_delete'
    bl_description="生成した推定面ガイドだけを削除します。作業メッシュの形状やマスクは変更しません。"
    bl_label='Delete estimated guide / 推定面を削除'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; ob=s.guide_object
        if guide_owned(ob):
            mesh=ob.data; s.guide_object=None; bpy.data.objects.remove(ob,do_unlink=True)
            if not mesh.users: bpy.data.meshes.remove(mesh)
        s.guide_dirty=True; guide_clear_cache(); guide_redraw(c)
        return {'FINISHED'}

class MRS_OT_guide_activate(bpy.types.Operator):
    bl_idname='mrs.guide_activate'
    bl_description="指定した作業メッシュをアクティブにしてSculpt Modeへ移ります。推定面は編集対象になりません。"
    bl_label='Activate working mesh / 作業メッシュをスカルプト対象にする'
    bl_options={'INTERNAL'}
    def execute(self,c):
        s=c.scene.mrs; ob=s.guide_target
        if not ob or ob.type!='MESH' or ob==s.guide_source or guide_owned(ob) or not c.view_layer.objects.get(ob.name):
            self.report({'ERROR'},'別の作業メッシュを指定してください'); return {'CANCELLED'}
        try:
            if c.object and c.object.mode!='OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
            ob.hide_set(False)
            if not ob.visible_get(): raise ValueError('作業メッシュのコレクションを表示してください')
            for item in c.selected_objects: item.select_set(False)
            ob.select_set(True); c.view_layer.objects.active=ob
            bpy.ops.object.mode_set(mode='SCULPT')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_guide_mask(bpy.types.Operator):
    bl_idname='mrs.guide_mask'
    bl_description="推定面の投影範囲内で距離に応じた保護マスクを生成します。範囲外のマスクは維持。頂点は移動しません。"
    bl_label='Mask using estimated guide / 推定面を基準にマスク'
    bl_options={'REGISTER','UNDO'}
    execute=MRS_OT_hole_limit.execute
    modal=MRS_OT_hole_limit.modal
    _finish=MRS_OT_hole_limit._finish
    cancel=mrs_progress_cancel
    def _process(self,c):
        s=c.scene.mrs; ob=s.guide_target; guide=s.guide_object
        if not guide_owned(guide) or s.guide_dirty:
            self.report({'ERROR'},'現在の設定で推定面を生成してください'); return {'CANCELLED'}
        if not ob or ob.type!='MESH' or ob==s.guide_source or guide_owned(ob) or c.object!=ob or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'別の作業メッシュをアクティブにしてDyntopoを解除してください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data; mask=mesh.attributes.get('.sculpt_mask')
            if mask and (mask.domain!='POINT' or mask.data_type!='FLOAT'): raise ValueError('不正なマスク属性')
            values=np.zeros(len(mesh.vertices),dtype=np.float32)
            if mask: mask.data.foreach_get('value',values)
            gm=guide.data; gm.calc_loop_triangles()
            coords=[guide.matrix_world@v.co for v in gm.vertices]
            tris=[tuple(t.vertices) for t in gm.loop_triangles]
            if not tris: raise ValueError('推定面がありません')
            tree=BVHTree.FromPolygons(coords,tris,all_triangles=True)
            axis=Vector(guide['mrs_guide_axis']).normalized()
            if s.guide_flip: axis=-axis
            reach=float(s.guide_reach); tol=float(s.guide_tolerance); mode=s.guide_mask_mode; add=s.guide_keep_mask
            if tol>reach: raise ValueError('許容距離を最大探索距離以下にしてください')
            matched=0; protected=0
            # A ray through the finite guide footprint avoids extrapolating across other holes.
            # Signed distance is measured along the local chart axis, not nearest vertex distance.
            for i,vtx in enumerate(mesh.vertices):
                if i%3000==0: yield 5+90*i/max(1,len(mesh.vertices)),f'Guide mask {i}/{len(mesh.vertices)}'
                p=ob.matrix_world@vtx.co
                q,n,idx,d=tree.ray_cast(p+axis*reach,-axis,2.*reach)
                if q is None: continue
                signed=(p-q).dot(axis); matched+=1
                keep=(abs(signed)<=tol if mode=='NEAR' else signed>tol if mode=='OUTER' else signed<-tol)
                if keep: values[i]=1.; protected+=1
                elif not add: values[i]=0.
            if not matched: raise ValueError('推定面に対応する作業メッシュの頂点がありません。位置・探索距離を確認してください')
            yield 98,'Applying guide mask'
            if not mask: mask=mesh.attributes.new('.sculpt_mask','FLOAT','POINT')
            mask.data.foreach_set('value',values); mesh.update(); ob.update_tag()
            self.report({'INFO'},f'保護頂点: {protected} / 対応頂点: {matched}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            guide_redraw(c)

def draw_guide_workflow(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    box.operator('mrs.extraction_pick_rim',text=tr('Pick rim for guide','推定面用の穴を指定'))
    if s.guide_source and s.guide_boundary_data:
        box.label(text=tr('Registered reference: ','登録済み基準: ')+s.guide_source.name,icon='CHECKMARK')
        box.operator('mrs.boundary_clear_registration',text=tr('Clear selection','推定面の穴指定を解除'))
    box.label(text=tr('Generate in Object Mode','Object Modeで生成'))
    box.prop(s,'guide_rings',text=tr('Reference rings','参照範囲（段数）'))
    numeric_help(box,s,'guide_rings')
    box.prop(s,'guide_resolution',text=tr('Resolution','推定面の細かさ'))
    numeric_help(box,s,'guide_resolution')
    row=box.row(); row.enabled=bool(s.guide_source and s.guide_boundary_data)
    row.operator('mrs.guide_build',text=tr('Generate / update guide','推定面を生成・更新'))
    if guide_owned(s.guide_object):
        if s.guide_dirty: box.label(text=tr('Settings changed: regenerate','設定変更：再生成'),icon='ERROR')
        box.prop(s,'guide_visible',text=tr('Show guide','推定面を表示'))
        box.prop(s,'guide_color',text=tr('Color','色'))
        box.prop(s,'guide_alpha',text=tr('Opacity','不透明度'))
        numeric_help(box,s,'guide_alpha')
        box.prop(s,'guide_xray',text=tr('Show through working mesh','透過表示'))
        box.prop(s,'guide_wire',text=tr('Wireframe','ワイヤー表示'))
        box.operator('mrs.guide_delete',text=tr('Delete guide','推定面を削除'))
    box.separator()
    row=box.row(); row.prop(s,'show_guide_mask',text=tr('Mask and edit working mesh','推定面マスク・手動修正'),icon='TRIA_DOWN' if s.show_guide_mask else 'TRIA_RIGHT',emboss=False)
    if not s.show_guide_mask: return
    mesh_field(box,s,'guide_target',tr('Working mesh','作業メッシュ'))
    box.operator('mrs.guide_activate',text=tr('Activate working mesh for sculpt','スカルプトに切替'))
    body=box.column()
    body.enabled=guide_owned(s.guide_object) and not s.guide_dirty
    body.prop(s,'guide_mask_mode',text=tr('Protect','マスクする範囲'))
    body.prop(s,'guide_tolerance',text=tr('Tolerance','許容距離'))
    numeric_help(body,s,'guide_tolerance')
    body.prop(s,'guide_reach',text=tr('Max search distance','探索距離（片側）'))
    numeric_help(body,s,'guide_reach')
    body.prop(s,'guide_flip',text=tr('Reverse inside/outside','内外の向きを反転'))
    body.prop(s,'guide_keep_mask',text=tr('Add to existing mask','既存マスクに追加'))
    body.label(text=tr('Outside guide footprint is unchanged','投影範囲外は保持'))
    body.operator('mrs.guide_mask',text=tr('Generate distance mask','マスクを生成'))
    row=box.row(align=True)
    row.enabled=bool(s.guide_target and s.guide_target==c.object and c.mode=='SCULPT')
    for action,en,jp in (('GROW','Grow','拡大'),('SHRINK','Shrink','縮小'),('INVERT','Invert','反転')):
        op=row.operator('mrs.native_mask_adjust',text=tr(en,jp)); op.action=action; op.guide=True
    box.prop(s,'base_mask_steps',text=tr('Adjustment steps','拡縮の段数'))
    numeric_help(box,s,'base_mask_steps')
    row=box.row(); row.enabled=bool(s.guide_target and s.guide_target==c.object and not guide_owned(c.object))
    row.operator('mrs.clear_mask',text=tr('Clear mask','マスク全解除')).use_target=False
    box.label(text=tr('Use standard Sculpt brushes','標準ブラシで修正'))


class MRS_OT_boundary_for_extraction(bpy.types.Operator):
    bl_idname='mrs.boundary_for_extraction'
    bl_description="穴の境界で指定した基準メッシュを面抽出側にも設定します。抽出処理は実行しません。"
    bl_label='Use boundary reference for extraction / 面抽出の基準に使う'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; ref=s.guide_source
        if not ref or ref==s.projection_target:
            self.report({'ERROR'},'別の基準メッシュを指定してください'); return {'CANCELLED'}
        s.projection_source=ref
        self.report({'INFO'},'面抽出の基準メッシュを設定しました')
        return {'FINISHED'}

class MRS_OT_boundary_clear_registration(bpy.types.Operator):
    bl_idname='mrs.boundary_clear_registration'
    bl_description="推定面・個別カーブ用の1穴登録を解除します。生成済みオブジェクトは削除しません。"
    bl_label='Clear registered hole / 穴の登録を解除'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; s.guide_boundary_data=''; s.guide_dirty=True
        s.extraction_rim_ref=None; s.extraction_rim_data=''
        projection_preview.pop('selected_batch',None)
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

def draw_boundary_tools(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    mesh_field(box,s,'guide_source',tr('Reference mesh','基準メッシュ'))
    if not s.guide_source and s.projection_source:
        box.label(text=tr('Defaults to extraction reference','未指定：抽出の基準'))
    row=box.row(align=True)
    row.operator('mrs.projection_boundary',text=tr('Detect / show','境界を表示'))
    row.operator('mrs.projection_clear',text=tr('Hide','非表示'))
    if projection_preview.get('count') is not None:
        box.label(text=tr('Detected loops: ','検出した穴: ')+str(projection_preview['count']))
    row=box.row(); row.enabled=bool(s.guide_source and s.guide_source!=s.projection_target)
    row.operator('mrs.boundary_for_extraction',text=tr('Use this reference for extraction','抽出の基準に設定'))
    box.separator()
    box.label(text=tr('Extraction detects all holes automatically','面抽出は全穴を自動検出'))
    sub=box.box()
    sub.prop(s,'show_boundary_curve',text=tr('Boundary curves','境界線カーブ'),icon='TRIA_DOWN' if s.show_boundary_curve else 'TRIA_RIGHT',emboss=False)
    if s.show_boundary_curve:
        sub.prop(s,'boundary_curve_scope',text=tr('Scope','対象範囲'))
        if s.boundary_curve_scope=='ONE':
            sub.operator('mrs.extraction_pick_rim',text=tr('Pick rim for curve','カーブ用の穴を指定'))
        sub.prop(s,'boundary_width',text=tr('Line thickness (radius)','太さ（半径）'))
        numeric_help(sub,s,'boundary_width')
        sub.prop(s,'boundary_curve_color',text=tr('Boundary color','境界線の色'))
        sub.operator('mrs.boundary_curve',text=tr('Create / update curves','線カーブを生成・更新'))
        if boundary_curve_owned(s.boundary_curve_object):
            ob=s.boundary_curve_object
            sub.prop(ob.data,'bevel_depth',text=tr('Current curve radius','現在の太さ'))
            if s.show_numeric_help and ja: sub.label(text='大きい＝太い線・即時反映')
            sub.operator('mrs.boundary_curve_material',text=tr('Apply / repair material','材質を修復'))
            if c.space_data.type=='VIEW_3D' and c.space_data.shading.type=='SOLID' and c.space_data.shading.color_type not in {'MATERIAL','OBJECT'}:
                sub.operator('mrs.boundary_curve_solid_color',text=tr('Show material colors in Solid','ソリッドの色を切替'))
            row=sub.row(align=True)
            for action,en,jp in (('SHOW','Show','表示'),('HIDE','Hide','非表示'),('DELETE','Delete','削除')):
                row.operator('mrs.boundary_curve_manage',text=tr(en,jp)).action=action
        sub.label(text=tr('Exact closed poly curves; no smoothing','実測輪郭を保持'))
    sub=box.box()
    sub.prop(s,'show_guide',text=tr('Estimated surface guide','推定表面ガイド'),icon='TRIA_DOWN' if s.show_guide else 'TRIA_RIGHT',emboss=False)
    if s.show_guide: draw_guide_workflow(sub,c)


# Provenance is an inferred geometric classification, not edit history.
PROVENANCE_NAMES=('ZEISS_original','CT_original','ZEISS_modified','CT_modified','Uncertain_or_seam')
PROVENANCE_JA=('基準メッシュ原本由来','作業メッシュ原本由来','基準メッシュ修正','作業メッシュ修正','不明・接合')
PROVENANCE_COLORS=('provenance_color_a','provenance_color_b','provenance_color_ap','provenance_color_bp','provenance_color_unknown')

def provenance_read(ob):
    if not ob or ob.type!='MESH' or ob.mode!='OBJECT':
        raise ValueError('4メッシュと任意の最終メッシュをObject Modeで指定してください')
    if any(m.show_viewport for m in ob.modifiers) or ob.data.shape_keys:
        raise ValueError(ob.name+': モディファイアを適用したメッシュを使用してください')
    mesh=ob.data; mesh.calc_loop_triangles()
    xyz=np.empty(len(mesh.vertices)*3,dtype=np.float32)
    mesh.vertices.foreach_get('co',xyz)
    transform=np.array(ob.matrix_world,dtype=np.float64)
    if abs(np.linalg.det(transform[:3,:3]))<1e-20:
        raise ValueError(ob.name+': スケールが不正です')
    xyz=xyz.reshape(-1,3).astype(np.float64)@transform[:3,:3].T+transform[:3,3]
    if not np.isfinite(xyz).all(): raise ValueError(ob.name+': 不正な座標')
    tris=np.empty(len(mesh.loop_triangles)*3,dtype=np.int32)
    mesh.loop_triangles.foreach_get('vertices',tris); tris=tris.reshape(-1,3)
    if not len(tris): raise ValueError(ob.name+': 面がありません')
    if np.linalg.det(transform[:3,:3])<0: tris=tris[:,[0,2,1]]
    return xyz,tris

def provenance_tree(xyz,tris):
    return BVHTree.FromPolygons(xyz.tolist(),tris.tolist(),all_triangles=True)

def provenance_samples(p):
    # Three corners inset from edges, three edge midpoints and centroid.
    # Sampling the interior also detects holes bridged by new triangles.
    return (p.mean(axis=0),
            .8*p[0]+.1*p[1]+.1*p[2],
            .1*p[0]+.8*p[1]+.1*p[2],
            .1*p[0]+.1*p[1]+.8*p[2],
            .5*p[0]+.5*p[1],.5*p[1]+.5*p[2],.5*p[2]+.5*p[0])

def provenance_error(tree,samples,normal,limit,cosine):
    maximum=0.
    for pt in samples:
        q,n,index,d=tree.find_nearest(Vector(pt),limit)
        if q is None or (cosine is not None and (n is None or abs(n.dot(normal))<cosine)):
            return float('inf')
        maximum=max(maximum,d)
    return maximum

def provenance_materials(mesh,s):
    # Per-face material slots plus a real corner color attribute for PLY.
    for name,prop in zip(PROVENANCE_NAMES,PROVENANCE_COLORS):
        mat=bpy.data.materials.new('MRS '+name)
        rgba=(*getattr(s,prop),1.)
        mat.diffuse_color=rgba; mat.use_nodes=True
        node=mat.node_tree.nodes.get('Principled BSDF')
        if node: node.inputs['Base Color'].default_value=rgba
        mesh.materials.append(mat)

def provenance_apply(mesh,labels,s):
    labels=np.asarray(labels,dtype=np.int32)
    mesh.polygons.foreach_set('material_index',labels)
    attr=mesh.attributes.new('mrs_provenance','INT','FACE')
    attr.data.foreach_set('value',labels)
    color=mesh.color_attributes.new(name='MRS_Provenance',type='FLOAT_COLOR',domain='CORNER')
    loop_count=np.empty(len(mesh.polygons),dtype=np.int32)
    mesh.polygons.foreach_get('loop_total',loop_count)
    palette=np.array([(*getattr(s,k),1.) for k in PROVENANCE_COLORS],dtype=np.float32)
    rgba=palette[np.repeat(labels,loop_count)]
    color.data.foreach_set('color',rgba.reshape(-1))
    mesh.color_attributes.active_color=color
    mesh.update()

class MRS_OT_provenance_generate(bpy.types.Operator):
    bl_idname='mrs.provenance_generate'
    bl_label='Generate colored mesh / 色分け済み統合メッシュを生成'
    bl_description='修正前後の4メッシュを面との距離で比較し、色と面ごとの由来IDを保存した別メッシュを作成します。Escで中断。元データは変更しません'
    bl_options={'REGISTER','UNDO'}
    execute=MRS_OT_hole_limit.execute
    modal=MRS_OT_hole_limit.modal
    _finish=MRS_OT_hole_limit._finish
    cancel=mrs_progress_cancel
    def _process(self,c):
        import math
        s=c.scene.mrs; out=None; mesh=None
        try:
            if c.mode!='OBJECT': raise ValueError('Object Modeで実行してください')
            if not c.preferences.edit.use_global_undo: raise ValueError('Global Undoを有効にしてください')
            inputs=[s.provenance_a,s.provenance_b,s.provenance_ap,s.provenance_bp]
            if any(o is None for o in inputs): raise ValueError('修正前後の4メッシュを登録してください')
            if len(set(o.as_pointer() for o in inputs))!=4: raise ValueError('4つの別オブジェクトを指定してください')
            tol=float(s.provenance_tolerance); match=float(s.provenance_match)
            tie=float(s.provenance_tie); cosine=math.cos(math.radians(s.provenance_normal)) if s.provenance_use_normals else None
            yield 2,'Reading original surfaces'
            ax,at=provenance_read(inputs[0]); bx,bt=provenance_read(inputs[1])
            a=provenance_tree(ax,at); b=provenance_tree(bx,bt)
            del ax,at,bx,bt
            yield 10,'Reading modified surfaces'
            apx,apt=provenance_read(inputs[2]); bpx,bpt=provenance_read(inputs[3])
            final=s.provenance_final
            if final:
                xyz,tris=provenance_read(final)
                ap=provenance_tree(apx,apt); bp=provenance_tree(bpx,bpt)
                del apx,apt,bpx,bpt
                split=0
            else:
                split=len(apt)
                xyz=np.concatenate((apx,bpx),axis=0)
                tris=np.concatenate((apt,bpt+len(apx)),axis=0)
                del apx,apt,bpx,bpt
            labels=np.full(len(tris),4,dtype=np.int32)
            for i,t in enumerate(tris):
                if i%1500==0: yield 15+75*i/max(1,len(tris)),f'Classifying faces {i}/{len(tris)}'
                p=xyz[t]; n=np.cross(p[1]-p[0],p[2]-p[0]); norm=float(np.linalg.norm(n))
                if norm<=1e-20: continue
                normal=Vector(n/norm); samples=provenance_samples(p)
                if final:
                    da=provenance_error(ap,samples,normal,match,cosine)
                    db=provenance_error(bp,samples,normal,match,cosine)
                    if not math.isfinite(min(da,db)): continue
                    if math.isfinite(da) and math.isfinite(db) and abs(da-db)<=tie: continue
                    side=0 if da<db else 1
                else: side=0 if i<split else 1
                err=provenance_error(a if side==0 else b,samples,normal,tol,cosine)
                labels[i]=side if math.isfinite(err) else side+2
            yield 92,'Creating colored mesh'
            mesh=bpy.data.meshes.new('MRS Provenance')
            mesh.from_pydata(xyz.tolist(),[],tris.tolist()); mesh.update()
            if mesh.validate(verbose=False): raise ValueError('不正な面があるため生成を中止しました')
            if len(mesh.polygons)!=len(labels): raise ValueError('面数が変化しました')
            provenance_materials(mesh,s); provenance_apply(mesh,labels,s)
            out=bpy.data.objects.new('MRS Colored Mesh',mesh); c.collection.objects.link(out)
            out['mrs_provenance_output']=1
            out['mrs_provenance_legend']=json.dumps({str(i):name for i,name in enumerate(PROVENANCE_NAMES)})
            out['mrs_provenance_inputs']=json.dumps([o.name for o in inputs]+([final.name] if final else []),ensure_ascii=False)
            out['mrs_provenance_tolerance']=tol
            out['mrs_provenance_match']=match
            out['mrs_provenance_tie']=tie
            out['mrs_provenance_use_normals']=bool(s.provenance_use_normals)
            out['mrs_provenance_normal_degrees']=float(s.provenance_normal)
            counts=np.bincount(labels,minlength=5)
            out['mrs_provenance_counts']=[int(x) for x in counts]
            s.provenance_output=out
            for ob in c.selected_objects: ob.select_set(False)
            out.select_set(True); c.view_layer.objects.active=out
            if c.space_data.type=='VIEW_3D':
                c.space_data.shading.color_type='MATERIAL'
                c.space_data.overlay.show_face_orientation=False
            self.report({'INFO'},' / '.join(f'{name}: {num}' for name,num in zip(PROVENANCE_JA,counts)))
            return {'FINISHED'}
        except Exception as ex:
            if out: bpy.data.objects.remove(out,do_unlink=True)
            if mesh and not mesh.users: bpy.data.meshes.remove(mesh)
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

class MRS_OT_provenance_recolor(bpy.types.Operator):
    bl_idname='mrs.provenance_recolor'
    bl_label='Update colors / 色だけ更新'
    bl_description='計算済みの由来IDを使って色だけ更新します。距離の再計算や頂点移動はしません'
    bl_options={'REGISTER','UNDO'}
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        yield 1,"色を準備 / Preparing colors"
        s=c.scene.mrs; ob=s.provenance_output
        if not ob or not ob.get('mrs_provenance_output') or ob.mode!='OBJECT':
            self.report({'ERROR'},'色分け結果をObject Modeで指定してください'); return {'CANCELLED'}
        mesh=ob.data; attr=mesh.attributes.get('mrs_provenance')
        color=mesh.color_attributes.get('MRS_Provenance')
        if not attr or attr.domain!='FACE' or not color or color.domain!='CORNER' or len(mesh.materials)!=5:
            self.report({'ERROR'},'由来属性または材質が変更されています'); return {'CANCELLED'}
        labels=np.empty(len(mesh.polygons),dtype=np.int32); attr.data.foreach_get('value',labels)
        if np.any((labels<0)|(labels>4)):
            self.report({'ERROR'},'由来IDが不正です'); return {'CANCELLED'}
        yield 70,"色を更新 / Updating colors"
        for mat,k in zip(mesh.materials,PROVENANCE_COLORS):
            rgba=(*getattr(s,k),1.)
            mat.diffuse_color=rgba
            node=mat.node_tree.nodes.get('Principled BSDF') if mat.use_nodes else None
            if node: node.inputs['Base Color'].default_value=rgba
        counts=np.empty(len(mesh.polygons),dtype=np.int32); mesh.polygons.foreach_get('loop_total',counts)
        palette=np.array([(*getattr(s,k),1.) for k in PROVENANCE_COLORS],dtype=np.float32)
        color.data.foreach_set('color',palette[np.repeat(labels,counts)].reshape(-1))
        mesh.polygons.foreach_set('material_index',labels); mesh.update()
        return {'FINISHED'}


# Working-mesh comparison. Keep original materials and existing vertex colors.
_COMPARE_ATTR='mrs_compare_class'
_COMPARE_COLOR='MRS_Comparison'
_COMPARE_OWNER='mrs_comparison_owned'
_COMPARE_PREV='mrs_comparison_previous_color'

def compare_objects(s):
    if s.compare_pair=='A': return s.provenance_a,s.provenance_ap,0,2
    return s.provenance_b,s.provenance_bp,1,3

def compare_attrs(ob):
    mesh=ob.data
    a=mesh.attributes.get(_COMPARE_ATTR); col=mesh.color_attributes.get(_COMPARE_COLOR)
    if not ob.get(_COMPARE_OWNER) or not a or a.domain!='FACE' or a.data_type!='INT' or not col or col.domain!='CORNER' or col.data_type!='FLOAT_COLOR':
        raise ValueError('比較結果がありません。差分を計算してください')
    return a,col

def compare_colors(ob,s):
    mesh=ob.data; attr,col=compare_attrs(ob)
    labels=np.empty(len(mesh.polygons),dtype=np.int32); attr.data.foreach_get('value',labels)
    if np.any((labels<0)|(labels>4)): raise ValueError('比較属性が不正です。再計算してください')
    totals=np.empty(len(mesh.polygons),dtype=np.int32); mesh.polygons.foreach_get('loop_total',totals)
    palette=np.array([(*getattr(s,k),1.) for k in PROVENANCE_COLORS],dtype=np.float32)
    col.data.foreach_set('color',palette[np.repeat(labels,totals)].reshape(-1)); mesh.update(); ob.update_tag()
    return col

def compare_restore_active(ob):
    if not ob or ob.type!='MESH': return
    mesh=ob.data
    active=mesh.color_attributes.active_color
    if active and active.name==_COMPARE_COLOR:
        prev=mesh.color_attributes.get(ob.get(_COMPARE_PREV,''))
        if prev: mesh.color_attributes.active_color=prev
        else:
            # No prior color attribute: stop using vertex-color shading on hide.
            other=next((a for a in mesh.color_attributes if a.name!=_COMPARE_COLOR),None)
            if other: mesh.color_attributes.active_color=other

def compare_show(c,s,ob):
    if not c.area or c.area.type!='VIEW_3D': raise ValueError('3Dビューから実行してください')
    _,col=compare_attrs(ob)
    previous=s.compare_display
    if previous and previous!=ob:
        if previous.mode!='OBJECT': raise ValueError('前の比較対象をObject Modeにしてください')
        compare_restore_active(previous)
    if previous!=ob:
        active=ob.data.color_attributes.active_color
        if not active or active.name!=_COMPARE_COLOR:
            ob[_COMPARE_PREV]=active.name if active else ''
    if not previous:
        s.compare_old_color_type=c.space_data.shading.color_type
        s.compare_old_orientation=c.space_data.overlay.show_face_orientation
    ob.data.color_attributes.active_color=col
    s.compare_display=ob
    c.space_data.shading.color_type='VERTEX'
    c.space_data.overlay.show_face_orientation=False
    ob.data.update(); ob.update_tag()
    c.area.tag_redraw()

def compare_hide(c,s):
    ob=s.compare_display
    if not ob: return
    if ob.mode!='OBJECT': raise ValueError('比較対象をObject Modeにしてください')
    compare_restore_active(ob)
    s.compare_display=None
    if c.area and c.area.type=='VIEW_3D':
        c.space_data.shading.color_type=s.compare_old_color_type or 'MATERIAL'
        c.space_data.overlay.show_face_orientation=s.compare_old_orientation
        c.area.tag_redraw()

class MRS_OT_compare_calculate(bpy.types.Operator):
    bl_idname='mrs.compare_calculate'
    bl_label='Compare / 差分を計算・更新'
    bl_description='指定ペアの修正前後を比較し、作業メッシュに専用色属性を追加します。元の形状・材質は変更しません。修正後は再計算してください。Escで中断'
    bl_options={'REGISTER','UNDO'}
    execute=MRS_OT_hole_limit.execute
    modal=MRS_OT_hole_limit.modal
    _finish=MRS_OT_hole_limit._finish
    cancel=mrs_progress_cancel
    def _process(self,c):
        import math
        s=c.scene.mrs; orig,ob,base,changed=compare_objects(s)
        sculpt=False
        try:
            if not orig or not ob or orig==ob or orig.data==ob.data: raise ValueError('比較する原本と別の作業メッシュを指定してください')
            if not c.preferences.edit.use_global_undo: raise ValueError('Global Undoを有効にしてください')
            if ob.data.users!=1: raise ValueError('作業メッシュのデータを単独ユーザー化してください')
            if c.mode=='SCULPT':
                if c.object!=ob or ob.use_dynamic_topology_sculpting: raise ValueError('作業メッシュをアクティブにしDyntopoをOFFにしてください')
                sculpt=True; bpy.ops.object.mode_set(mode='OBJECT')
            if c.mode!='OBJECT' or orig.mode!='OBJECT' or ob.mode!='OBJECT': raise ValueError('Object Modeまたは作業対象のSculpt Modeで実行してください')
            if s.compare_display and s.compare_display!=ob and s.compare_display.mode!='OBJECT': raise ValueError('前の比較対象をObject Modeにしてください')
            mesh=ob.data
            if mesh.attributes.get(_COMPARE_ATTR) or mesh.attributes.get(_COMPARE_COLOR):
                compare_attrs(ob)
            yield 2,'Reading reference'
            xyz,tris=provenance_read(orig); tree=provenance_tree(xyz,tris); del xyz,tris
            yield 12,'Reading working mesh'
            xyz,tris=provenance_read(ob)
            # Map each tessellated triangle back to its original polygon.
            parents=np.empty(len(tris),dtype=np.int32); mesh.loop_triangles.foreach_get('polygon_index',parents)
            labels=np.full(len(mesh.polygons),base,dtype=np.int32)
            valid=np.zeros(len(mesh.polygons),dtype=bool)
            tol=float(s.provenance_tolerance); cosine=math.cos(math.radians(s.provenance_normal)) if s.provenance_use_normals else None
            for i,t in enumerate(tris):
                if i%1500==0: yield 15+78*i/max(1,len(tris)),f'Comparing {i}/{len(tris)}'
                p=xyz[t]; n=np.cross(p[1]-p[0],p[2]-p[0]); norm=float(np.linalg.norm(n))
                parent=int(parents[i])
                if norm<=1e-20: continue
                valid[parent]=True
                if not math.isfinite(provenance_error(tree,provenance_samples(p),Vector(n/norm),tol,cosine)):
                    labels[parent]=changed
            labels[~valid]=4
            yield 96,'Applying comparison colors'
            # Only write after all expensive computation has completed.
            if s.compare_display!=ob:
                prev=mesh.color_attributes.active_color
                if not prev or prev.name!=_COMPARE_COLOR: ob[_COMPARE_PREV]=prev.name if prev else ''
            attr=mesh.attributes.get(_COMPARE_ATTR)
            if not attr: attr=mesh.attributes.new(_COMPARE_ATTR,'INT','FACE')
            col=mesh.color_attributes.get(_COMPARE_COLOR)
            if not col: col=mesh.color_attributes.new(name=_COMPARE_COLOR,type='FLOAT_COLOR',domain='CORNER')
            ob[_COMPARE_OWNER]=1
            attr.data.foreach_set('value',labels)
            ob['mrs_comparison_reference']=orig.name
            ob['mrs_comparison_pair']=s.compare_pair
            ob['mrs_comparison_tolerance']=tol
            ob['mrs_comparison_use_normals']=bool(s.provenance_use_normals)
            ob['mrs_comparison_normal_degrees']=float(s.provenance_normal)
            ob['mrs_comparison_counts']=[int(x) for x in np.bincount(labels,minlength=5)]
            compare_colors(ob,s); compare_show(c,s,ob)
            self.report({'INFO'},f'一致: {int(np.sum(labels==base))} / 差分: {int(np.sum(labels==changed))} / 不明: {int(np.sum(labels==4))}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and c.object==ob and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            if c.area: c.area.tag_redraw()

class MRS_OT_compare_display(bpy.types.Operator):
    bl_idname='mrs.compare_display'
    bl_label='Comparison display / 比較色の表示'
    bl_description='比較結果の表示・非表示・色のみ更新。形状と材質は変更しません。形状を修正したら差分を再計算してください'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[('SHOW','Show','計算済み比較色を表示'),('HIDE','Hide','比較色を非表示'),('RECOLOR','Recolor','判定を変えずに色を更新')])
    execute=mrs_progress_execute
    modal=mrs_progress_modal
    cancel=mrs_progress_cancel
    def _process(self,c):
        yield 1,"色を準備 / Preparing colors"
        s=c.scene.mrs; orig,target,_,_=compare_objects(s)
        ob=s.compare_display if self.action=='HIDE' else target
        sculpt=False
        try:
            if not ob: raise ValueError('比較対象を指定してください')
            if ob.mode=='SCULPT':
                if c.object!=ob or ob.use_dynamic_topology_sculpting: raise ValueError('DyntopoをOFFにしてください')
                sculpt=True; bpy.ops.object.mode_set(mode='OBJECT')
            if ob.mode!='OBJECT': raise ValueError('Object ModeまたはSculpt Modeで実行してください')
            yield 70,"色を更新 / Updating colors"
            if self.action=='HIDE': compare_hide(c,s)
            else:
                if not orig or ob.get('mrs_comparison_reference')!=orig.name or ob.get('mrs_comparison_pair')!=s.compare_pair: raise ValueError('現在のペアで差分を計算してください')
                if self.action=='RECOLOR': compare_colors(ob,s)
                compare_show(c,s,ob)
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and c.object==ob and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')

class MRS_OT_provenance_nav(bpy.types.Operator):
    bl_idname='mrs.provenance_nav'
    bl_label='Color workflow navigation / 色分けの工程'
    bl_description='色分け工程を切り替えます。処理や再計算は自動実行しません'
    bl_options={'INTERNAL'}
    step: IntProperty(min=0,max=3)
    def execute(self,c):
        c.scene.mrs.provenance_step=self.step
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

def draw_provenance(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    steps=[('Register','登録'),('Compare','比較'),('Review','確認・更新'),('Output','統合出力')]
    step=s.provenance_step
    row=box.row(align=True)
    for i,(en,jp) in enumerate(steps):
        row.operator('mrs.provenance_nav',text=str(i+1),depress=step==i).step=i
    box.label(text=f'{step+1} / 4  '+steps[step][int(ja)])
    def entry(prop,col,en,jp):
        box.label(text=tr(en,jp))
        row=box.row(align=True); split=row.split(factor=.78,align=True)
        split.prop(s,prop,text=''); split.prop(s,col,text='')
    if step==0:
        entry('provenance_a','provenance_color_a','A: Reference original','A：基準メッシュ原本')
        entry('provenance_b','provenance_color_b','B: Working mesh original','B：作業メッシュ原本')
        entry('provenance_ap','provenance_color_ap',"A': Reference edited","A'：基準メッシュ修正後")
        entry('provenance_bp','provenance_color_bp',"B': Working mesh edited","B'：作業メッシュ修正後")
        box.label(text=tr('Only one pair is needed to compare','比較だけなら1ペアでOK'))
    elif step==1 or step==2:
        box.prop(s,'compare_pair',text=tr('Pair','比較対象'))
        if s.compare_pair=='A':
            entry('provenance_a','provenance_color_a','Original','基準メッシュ原本')
            entry('provenance_ap','provenance_color_ap','Working','基準メッシュ修正中')
        else:
            entry('provenance_b','provenance_color_b','Original','作業メッシュ原本')
            entry('provenance_bp','provenance_color_bp','Working','作業メッシュ修正中')
        box.prop(s,'provenance_tolerance',text=tr('Change tolerance','差分許容距離'))
        numeric_help(box,s,'provenance_tolerance')
        box.prop(s,'provenance_use_normals',text=tr('Also compare normals','法線角度も比較する'))
        if s.provenance_use_normals:
            box.prop(s,'provenance_normal',text=tr('Normal tolerance (deg)','法線角度許容差（度）'))
            numeric_help(box,s,'provenance_normal')
        box.prop(s,'provenance_color_unknown',text=tr('Unknown','不明の色'))
        row=box.row(); row.scale_y=1.4
        row.operator('mrs.compare_calculate',text=tr('Calculate / update difference','差分を計算・更新'))
        orig,ob,_,_=compare_objects(s)
        if ob and orig and ob.get(_COMPARE_OWNER) and ob.get('mrs_comparison_reference')==orig.name and ob.get('mrs_comparison_pair')==s.compare_pair:
            counts=ob.get('mrs_comparison_counts')
            if counts:
                base,changed=(0,2) if s.compare_pair=='A' else (1,3)
                box.label(text=tr('Last result: ','前回の結果：')+f'{counts[base]} / {counts[changed]}')
                box.label(text=tr('Original / changed faces','一致面数 / 差分面数'))
            row=box.row(align=True)
            row.operator('mrs.compare_display',text=tr('Show','表示')).action='SHOW'
            row.operator('mrs.compare_display',text=tr('Recolor','色だけ更新')).action='RECOLOR'
        if s.compare_display:
            box.label(text=tr('Displaying: ','表示中：')+s.compare_display.name)
            box.operator('mrs.compare_display',text=tr('Hide comparison colors','比較色を非表示')).action='HIDE'
        box.label(text=tr('Edit working mesh; recalculate after edits','修正後に再計算'))
        box.label(text=tr('Solid vertex colors; original material unchanged','頂点色表示・材質保持'))
    else:
        mesh_field(box,s,'provenance_final',tr('Final (optional)','最終統合メッシュ（任意）'))
        box.prop(s,'provenance_color_unknown',text=tr('Unknown / seam','不明・接合部の色'))
        box.prop(s,'provenance_tolerance',text=tr('Change tolerance','差分許容距離'))
        numeric_help(box,s,'provenance_tolerance')
        box.prop(s,'provenance_use_normals',text=tr('Also compare normals','法線角度も比較する'))
        if s.provenance_use_normals:
            box.prop(s,'provenance_normal',text=tr('Normal tolerance (deg)','法線の角度許容差（度）'))
            numeric_help(box,s,'provenance_normal')
        if s.provenance_final:
            box.prop(s,'provenance_match',text=tr('Final match distance','最終面の対応距離'))
            numeric_help(box,s,'provenance_match')
            box.prop(s,'provenance_tie',text=tr('Ambiguity distance','由来の曖昧判定距離'))
            numeric_help(box,s,'provenance_tie')
        else: box.label(text=tr('Combines objects without welding','2メッシュ結合・溶接なし'),icon='INFO')
        box.label(text=tr('Output requires all four meshes','出力には4メッシュ必要'))
        row=box.row(); row.scale_y=1.4
        row.operator('mrs.provenance_generate',text=tr('Generate colored mesh','色分けメッシュを生成'))
        if s.provenance_output and s.provenance_output.get('mrs_provenance_output'):
            box.label(text=s.provenance_output.name,icon='CHECKMARK')
            box.operator('mrs.provenance_recolor',text=tr('Update colors only','色だけ更新'))
        box.label(text=tr('Save BLEND or export OBJ+MTL / PLY','BLEND保存・OBJ+MTL / PLY出力対応'))
    if step in (0,3) and s.compare_display:
        box.operator('mrs.compare_display',text=tr('Hide comparison colors','比較色を非表示')).action='HIDE'
    box.separator()
    row=box.row(align=True)
    if step>0: row.operator('mrs.provenance_nav',text=tr('Back','戻る'),icon='TRIA_LEFT').step=step-1
    if step<3: row.operator('mrs.provenance_nav',text=tr('Next','次へ'),icon='TRIA_RIGHT').step=step+1
    ui_lines(box,tr('Geometric estimate','形状差分による推定'),tr('Not edit history','編集履歴ではない'))

# Local surface clone: fixed tangent charts for each stroke, source snapshot
# frozen at Ctrl-click. No sculpt brush registration or global keymap.
def clone_geometry(ob):
    xyz,tris=provenance_read(ob)
    mesh=ob.data
    parents=np.empty(len(tris),dtype=np.int32)
    mesh.loop_triangles.foreach_get('polygon_index',parents)
    hidden=np.empty(len(mesh.polygons),dtype=bool)
    mesh.polygons.foreach_get('hide',hidden)
    tris=tris[~hidden[parents]]
    if not len(tris): raise ValueError('表示されている面がありません')
    return xyz,provenance_tree(xyz,tris)

def clone_frame(point,normal,view_right):
    n=normal.normalized()
    x=view_right-n*view_right.dot(n)
    if x.length_squared<1e-12:
        v=Vector((1,0,0)) if abs(n.x)<.9 else Vector((0,1,0))
        x=v-n*v.dot(n)
    x.normalize()
    return point.copy(),x,n.cross(x).normalized(),n

def clone_height(tree,frame,u,v,depth):
    p,x,y,n=frame
    base=p+x*u+y*v
    q,normal,idx,d=tree.ray_cast(base+n*depth,-n,2*depth)
    if q is None or normal is None or abs(normal.dot(n))<.08: return None
    return (q-base).dot(n)

class MRS_OT_clone_surface(bpy.types.Operator):
    bl_idname='mrs.clone_surface'
    bl_label='Surface clone stamp / 形状コピースタンプ'
    bl_description='Ctrlクリックでコピー元を指定し、左ドラッグで凹凸を転写。ブラシ移動とともにコピー元も移動。Enterで確定、Escで全取消、Ctrl+Zで直前のストロークを取り消す。既存マスクを保護可能'
    bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        ob=c.object; s=c.scene.mrs
        if not c.area or c.area.type!='VIEW_3D' or not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'}:
            self.report({'ERROR'},'転写先メッシュを選択し、Object / Sculpt Modeで実行してください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Global Undoを有効にしてください'); return {'CANCELLED'}
        src=s.clone_source or ob
        if src!=ob and (src.type!='MESH' or src.mode!='OBJECT' or src.data==ob.data):
            self.report({'ERROR'},'コピー元には別の独立したObject Modeメッシュを指定してください'); return {'CANCELLED'}
        if ob.data.users!=1 or ob.data.shape_keys or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'単独ユーザーのメッシュを使用し、DyntopoをOFFにしてください'); return {'CANCELLED'}
        self.ob=ob; self.src=src; self.area=c.area
        self.region=next((r for r in c.area.regions if r.type=='WINDOW'),None)
        self.rv=c.space_data.region_3d
        if not self.region or not self.rv:
            self.report({'ERROR'},'通常の3Dビューで実行してください'); return {'CANCELLED'}
        self.sculpt=ob.mode=='SCULPT'; self.handle=None
        self.start=None; self.source_frame=None; self.source_tree=None
        self.hover=None; self.source_cursor=None; self.dragging=False
        self.undo=[]; self.redo=[]; self.stroke_old={}; self.stroke_weights={}
        self.changed=False; self.radius=float(s.clone_radius)
        self.strength=float(s.clone_strength); self.falloff=float(s.clone_falloff)
        self.depth=float(s.clone_depth); self.protect=bool(s.clone_protect_mask)
        try:
            if self.sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            self.mesh=ob.data
            self.start=np.empty(len(self.mesh.vertices)*3,dtype=np.float32)
            self.mesh.vertices.foreach_get('co',self.start)
            self.start=self.start.reshape(-1,3)
            self.matrix=ob.matrix_world.copy(); self.inv=self.matrix.inverted()
            self.refresh_target()
            self.handle=bpy.types.SpaceView3D.draw_handler_add(self._draw_clone,(),'WINDOW','POST_VIEW')
            _bridge_preview_handlers.add(self.handle)
            self.header()
            c.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except Exception as ex:
            self.finish(c)
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}

    def refresh_target(self):
        self.xyz,self.target_tree=clone_geometry(self.ob)

    def header(self):
        self.area.header_text_set(f'形状コピー | Ctrl+クリック: コピー元 | 左ドラッグ: 転写 | [ / ]: 半径 {self.radius:.4g} | Ctrl+Z: Undo | Enter: 確定 | Esc: 取消')
        self.area.tag_redraw()

    def xy(self,e):
        return (e.mouse_x-self.region.x,e.mouse_y-self.region.y)

    def inside(self,xy):
        return 0<=xy[0]<self.region.width and 0<=xy[1]<self.region.height

    def pick(self,tree,xy):
        direction=vu.region_2d_to_vector_3d(self.region,self.rv,xy)
        origin=vu.region_2d_to_origin_3d(self.region,self.rv,xy)
        p,n,idx,d=tree.ray_cast(origin,direction)
        if p is None or n is None or n.length_squared<1e-20: return None
        if n.dot(direction)>0: n=-n
        return p,n.normalized()

    def capture(self,xy):
        _,tree=clone_geometry(self.src)
        hit=self.pick(tree,xy)
        if not hit: raise ValueError('コピー元の表面をCtrlクリックしてください')
        frame=clone_frame(*hit,self.rv.view_rotation@Vector((1,0,0)))
        h=clone_height(tree,frame,0.,0.,self.depth)
        if h is None or abs(h)>max(1e-6,self.depth*1e-4):
            raise ValueError('別の面が探索範囲に入っています。最大探索距離を小さくしてください')
        self.source_tree=tree; self.source_frame=frame
        self.source_cursor=hit[0]
        self.header()

    def begin_stroke(self,xy):
        if self.source_frame is None: raise ValueError('先にCtrlクリックでコピー元を指定してください')
        hit=self.pick(self.target_tree,xy)
        if not hit: return
        frame=clone_frame(*hit,self.rv.view_rotation@Vector((1,0,0)))
        h=clone_height(self.target_tree,frame,0.,0.,self.depth)
        if h is None or abs(h)>max(1e-6,self.depth*1e-4):
            raise ValueError('転写先の別の面が探索範囲に入っています。探索距離を小さくしてください')
        self.target_frame=frame
        mesh=self.mesh; n=len(mesh.vertices)
        self.stroke_local=np.empty(n*3,dtype=np.float32)
        mesh.vertices.foreach_get('co',self.stroke_local); self.stroke_local=self.stroke_local.reshape(-1,3)
        self.mask=np.zeros(n,dtype=np.float32)
        attr=mesh.attributes.get('.sculpt_mask')
        if self.protect and attr and attr.domain=='POINT': attr.data.foreach_get('value',self.mask)
        hidden=np.empty(n,dtype=bool); mesh.vertices.foreach_get('hide',hidden)
        self.kd=KDTree(n)
        for i,p in enumerate(self.xyz): self.kd.insert(Vector(p),i)
        self.kd.balance(); self.hidden=hidden
        self.stroke_old={}; self.stroke_weights={}
        self.dragging=True; self.last_xy=xy; self.last_hit=hit[0]
        self.dab(hit)

    def dab(self,hit):
        import math
        p,n=hit; anchor,x,y,axis=self.target_frame
        delta=p-anchor; u0=delta.dot(x); v0=delta.dot(y)
        sp,sx,sy,sn=self.source_frame
        h0=clone_height(self.source_tree,self.source_frame,u0,v0,self.depth)
        self.source_cursor=sp+sx*u0+sy*v0+(sn*h0 if h0 is not None else Vector((0,0,0)))
        self.hover=hit
        # Fixed charts preserve the same source-to-target mapping throughout a stroke.
        # Check target visibility in its chart to avoid moving the wall behind it.
        if h0 is None: return
        radius=self.radius; eps=max(1e-7,min(radius*.01,self.depth*.01))
        touched=False
        for q,i,dist in self.kd.find_range(p,radius):
            if self.hidden[i] or self.mask[i]>=.999999: continue
            rel=q-anchor; u=rel.dot(x); v=rel.dot(y); z=rel.dot(axis)
            r=math.hypot(u-u0,v-v0)/radius
            if r>=1 or abs(z)>self.depth: continue
            if self.falloff>0:
                t=max(0.,min(1.,(1.-r)/self.falloff)); fall=t*t*(3.-2.*t)
            else: fall=1.
            w=self.strength*fall*(1.-max(0.,min(1.,float(self.mask[i]))))
            if w<=self.stroke_weights.get(i,0.)+1e-8: continue
            zt=clone_height(self.target_tree,self.target_frame,u,v,self.depth)
            if zt is None or abs(zt-z)>eps: continue
            zs=clone_height(self.source_tree,self.source_frame,u,v,self.depth)
            if zs is None: continue
            displacement=(zs-z)*w
            self.stroke_weights[i]=w
            if abs(displacement)<1e-10 and i not in self.stroke_old: continue
            if i not in self.stroke_old: self.stroke_old[i]=self.stroke_local[i].copy()
            self.changed=True
            self.mesh.vertices[i].co=self.inv@(q+axis*displacement)
            touched=True
        if touched:
            self.mesh.update(); self.ob.update_tag(); self.changed=True

    def move_stroke(self,xy):
        hit=self.pick(self.target_tree,xy)
        if hit is None: return
        distance=(hit[0]-self.last_hit).length
        if distance<self.radius*.10:
            self.hover=hit; return
        import math
        count=max(1,min(24,int(math.ceil(distance/max(1e-9,self.radius*.18)))))
        a=self.last_xy
        for j in range(1,count+1):
            f=j/count; pos=(a[0]+(xy[0]-a[0])*f,a[1]+(xy[1]-a[1])*f)
            h=self.pick(self.target_tree,pos)
            if h: self.dab(h)
        self.last_xy=xy; self.last_hit=hit[0]

    def end_stroke(self):
        if not self.dragging: return
        self.dragging=False
        if self.stroke_old:
            new={i:self.mesh.vertices[i].co.copy() for i in self.stroke_old}
            self.undo.append((self.stroke_old,new)); self.undo=self.undo[-20:]; self.redo.clear()
            self.refresh_target()
        self.stroke_old={}; self.stroke_weights={}
        self.kd=None; self.stroke_local=None; self.mask=None; self.hidden=None

    def undo_stroke(self,redo=False):
        stack=self.redo if redo else self.undo
        if not stack: return
        old,new=stack.pop()
        for i,p in (new if redo else old).items(): self.mesh.vertices[i].co=p
        (self.undo if redo else self.redo).append((old,new))
        self.mesh.update(); self.ob.update_tag(); self.refresh_target()

    def _draw_clone(self):
        if bpy.context.area!=self.area: return
        import math
        shader=gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA'); gpu.state.depth_test_set('NONE')
        try:
            def ring(p,n,color):
                _,x,y,_=clone_frame(p,n,self.rv.view_rotation@Vector((1,0,0)))
                pts=[p+self.radius*(x*math.cos(2*math.pi*i/48)+y*math.sin(2*math.pi*i/48)) for i in range(49)]
                shader.bind(); shader.uniform_float('color',color)
                batch_for_shader(shader,'LINE_STRIP',{'pos':pts}).draw(shader)
                batch_for_shader(shader,'LINES',{'pos':[p-x*self.radius*.13,p+x*self.radius*.13,p-y*self.radius*.13,p+y*self.radius*.13]}).draw(shader)
            if self.source_frame:
                ring(self.source_cursor if self.source_cursor is not None else self.source_frame[0],self.source_frame[3],(.15,.65,1.,.95))
            if self.hover: ring(self.hover[0],self.hover[1],(1.,.65,.15,.95))
        finally:
            gpu.state.blend_set('NONE'); gpu.state.depth_test_set('NONE')

    def finish(self,c):
        if self.handle is not None and self.handle in _bridge_preview_handlers:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
            _bridge_preview_handlers.discard(self.handle)
        self.handle=None
        try:
            if self.sculpt and c.object==self.ob and self.ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
        finally:
            if self.area: self.area.header_text_set(None); self.area.tag_redraw()

    def cancel_session(self,c):
        if self.changed and self.start is not None and self.ob.mode=='OBJECT' and self.ob.data==self.mesh and len(self.mesh.vertices)==len(self.start):
            self.mesh.vertices.foreach_set('co',self.start.reshape(-1)); self.mesh.update(); self.ob.update_tag()
        self.finish(c)
        return {'CANCELLED'}

    def cancel(self,c):
        self.cancel_session(c)

    def modal(self,c,e):
        try:
            if c.object!=self.ob or self.ob.mode!='OBJECT' or self.ob.data!=self.mesh or len(self.mesh.vertices)!=len(self.start):
                self.report({'ERROR'},'作業対象が変わったため終了します')
                return self.cancel_session(c)
            if e.type=='ESC' and e.value=='PRESS': return self.cancel_session(c)
            if e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS':
                self.end_stroke()
                c.scene.mrs.clone_radius=self.radius
                self.finish(c); return {'FINISHED'} if self.changed else {'CANCELLED'}
            if e.type=='Z' and e.ctrl and e.value=='PRESS':
                if not self.dragging: self.undo_stroke(e.shift)
                self.area.tag_redraw(); return {'RUNNING_MODAL'}
            if e.type in {'LEFT_BRACKET','RIGHT_BRACKET'} and e.value=='PRESS' and not self.dragging:
                self.radius=max(.000001,self.radius*(1.2 if e.type=='RIGHT_BRACKET' else 1/1.2)); self.header(); return {'RUNNING_MODAL'}
            if e.type in {'MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE','WHEELINMOUSE','WHEELOUTMOUSE','TRACKPADPAN','TRACKPADZOOM','NDOF_MOTION'}:
                return {'RUNNING_MODAL'} if self.dragging else {'PASS_THROUGH'}
            xy=self.xy(e)
            if e.type=='LEFTMOUSE' and e.value=='RELEASE' and self.dragging:
                if self.inside(xy): self.move_stroke(xy)
                self.end_stroke(); self.area.tag_redraw(); return {'RUNNING_MODAL'}
            if not self.inside(xy): return {'RUNNING_MODAL'}
            if e.type=='LEFTMOUSE' and e.value=='PRESS' and not self.dragging:
                if e.ctrl: self.capture(xy)
                else: self.begin_stroke(xy)
            elif e.type=='MOUSEMOVE':
                if self.dragging: self.move_stroke(xy)
                else:
                    self.hover=self.pick(self.target_tree,xy)
                    if self.source_frame: self.source_cursor=self.source_frame[0]
                self.area.tag_redraw()
            return {'RUNNING_MODAL'}
        except ValueError as ex:
            self.report({'WARNING'},str(ex))
            if self.dragging:
                try: self.end_stroke()
                except Exception: return self.cancel_session(c)
            return {'RUNNING_MODAL'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return self.cancel_session(c)

def draw_clone_tools(box,c):
    s=c.scene.mrs; ja=s.language=='JA'
    def tr(en,jp): return jp if ja else en
    mesh_field(box,s,'clone_source',tr('Source (optional)','コピー元（任意）'))
    box.label(text=tr('Blank: copy from active mesh','空欄：自身からコピー'))
    box.prop(s,'clone_radius',text=tr('Radius','ブラシ半径'))
    if s.show_numeric_help and ja: box.label(text='大きい＝広い範囲（実距離）')
    box.prop(s,'clone_strength',text=tr('Strength','転写の強さ'))
    if s.show_numeric_help and ja: box.label(text='大きい＝コピー元の凹凸に近づく')
    box.prop(s,'clone_falloff',text=tr('Edge fade','境界のぼかし'))
    if s.show_numeric_help and ja: box.label(text='大きい＝広くなじませる')
    box.prop(s,'clone_depth',text=tr('Search depth (one side)','探索距離（片側）'))
    if s.show_numeric_help and ja: box.label(text='大きい＝深い凹凸も転写・裏面注意')
    box.prop(s,'clone_protect_mask',text=tr('Protect masked vertices','既存マスクを保護'))
    row=box.row(); row.scale_y=1.4
    row.operator('mrs.clone_surface',text=tr('Start clone stamp','スタンプ開始'))
    ui_lines(box,tr('Ctrl+click: source','Ctrl＋クリック：コピー元'),tr('Left drag: clone','左ドラッグ：転写'))
    box.label(text=tr('Enter: finish / Esc: cancel','Enter：確定／Esc：全取消'))
    ui_lines(box,tr('Ctrl+Z: undo stroke','Ctrl＋Z：1筆戻る'),tr('[ ]: radius','[ ]：半径'))
    box.label(text=tr('Local relief only; does not create faces','凹凸のみ転写・面追加なし'),icon='INFO')

class MRS_PT_panel(bpy.types.Panel):
    bl_label='Mesh Reference Sculpt v0.34.6'; bl_idname='MRS_PT_panel'; bl_space_type='VIEW_3D'; bl_region_type='UI'; bl_category='Reference Sculpt'
    def draw(self,c):
        l=self.layout; s=c.scene.mrs
        job=_mrs_jobs.get(c.window.as_pointer()) if c.window else None
        if job:
            box=l.box()
            box.label(text=job['label'])
            box.label(text=job['stage'])
            box.progress(factor=job['progress']/100.,type='BAR',text=f'{job["progress"]:.0f}%')
            box.label(text=mrs_progress_text(job,s.language=='JA'))
            if not job.get('no_cancel'): box.label(text='Esc：中断' if s.language=='JA' else 'Esc: Cancel')
            return
        l.prop(s,'language',expand=True)
        l.prop(s,'show_numeric_help',text='数値の説明を表示' if s.language=='JA' else 'Show numeric help')
        ja=s.language=='JA'
        def tr(en,jp): return jp if ja else en
        def section(key,en,jp,prop=None):
            box=l.box()
            row=box.row()
            prop=prop or 'show_'+key
            opened=getattr(s,prop)
            row.prop(s,prop,text=tr(en,jp),icon='TRIA_DOWN' if opened else 'TRIA_RIGHT',emboss=False)
            return box.column() if opened else None
        box=section('boundary','Hole boundaries','穴の境界')
        if box is not None: draw_boundary_tools(box,c)
        box=section('extract','Surface extraction','面を抽出',prop='workflow_active')
        if box is not None: draw_extraction_workflow(box,c)
        box=section('cleanup','Surface cleanup','ゴミ取り',prop='cleanup_active')
        if box is not None: draw_cleanup_workflow(box,c)
        box=section('bridge','Mesh Bridge','メッシュブリッジ')
        if box is not None:
            bridge_panel=box
            box=bridge_panel.box()
            box.label(text=tr('Local hole fill','2メッシュ間穴埋め'),icon='MOD_BOOLEAN')
            ui_lines(box,tr('Select rim edges in Edit Mode','編集モードで境界を手動選択'),tr('One or two meshes','1メッシュでも可'))
            if c.mode=='EDIT_MESH' and c.object:
                box.label(text=tr('Working: ','作業：')+c.object.name)
            box.prop(s,'bridge_spacing',text=tr('Mesh spacing','メッシュ間隔'))
            numeric_help(box,s,'bridge_spacing')
            box.prop(s,'bridge_smooth',text=tr('Interior smoothing','平滑化回数'))
            numeric_help(box,s,'bridge_smooth')
            row=box.row(); row.scale_y=1.3
            row.enabled=c.mode=='EDIT_MESH'
            row.operator_context='INVOKE_DEFAULT'
            row.operator('mrs.bridge_seam',text=tr('Fill selected boundary','穴埋めを開始'))
            box.label(text=tr('Enter: apply / Esc: cancel','Enter：適用／Esc：中止'))
            box=bridge_panel.box()
            box.label(text=tr('Point patch','点打ちパッチ'),icon='MESH_DATA')
            box.label(text=tr('Uses mesh spacing above','上のメッシュ間隔を使用'))
            box.operator('mrs.bridge',text=tr('Start picking points','点を打つ'))
            ui_lines(box,tr('Pick 3+ points in order','外周順に3点以上'),tr('Enter: create surface','Enter：面を作成'))
        box=section('clone','Surface clone stamp','形状コピースタンプ')
        if box is not None: draw_clone_tools(box,c)
        box=section('provenance','Color classification','色分け')
        if box is not None:
            draw_provenance(box,c)
        box=section('orientation','Face orientation','面の表裏をそろえる')
        if box is not None:
            box.label(text=tr('Mask the area to change','変更したい範囲をマスク'))
            box.label(text=tr('Click a correctly oriented reference face','基準となる面をクリック'))
            box.prop(s,'orient_scope',text=tr('Scope','対象範囲'))
            if c.space_data.type=='VIEW_3D':
                box.prop(c.space_data.overlay,'show_face_orientation',text=tr('Show face orientation','表裏の色表示'))
            box.operator('mrs.orient_mask',text=tr('Match clicked face','面の向きをそろえる'))
            box.label(text=tr('Use on local patches, not entire folded solids','局所面向け・内壁に注意'),icon='INFO')


classes=(MRSSettings,MRS_OT_add_seed,MRS_OT_rim,MRS_OT_clear_rim,MRS_OT_classify,MRS_OT_projection_boundary,MRS_OT_projection_clear,MRS_OT_clip,MRS_OT_base_mask,MRS_OT_boundary_curve,MRS_OT_boundary_curve_material,MRS_OT_boundary_curve_solid_color,MRS_OT_clear_mask,MRS_OT_overlap_mask,MRS_OT_select_reference,MRS_OT_hole_limit,MRS_OT_purge_overlap,MRS_OT_native_mask_adjust,MRS_OT_outline_mask,MRS_OT_review_mask,MRS_OT_extract_mask,MRS_OT_orient_mask,MRS_OT_debris,MRS_OT_bridge,MRS_OT_bridge_seam,MRS_OT_cleanup_nav,MRS_OT_cleanup_activate,MRS_OT_guide_build,MRS_OT_guide_delete,MRS_OT_guide_activate,MRS_OT_guide_mask,MRS_OT_boundary_curve_manage,MRS_OT_boundary_for_extraction,MRS_OT_boundary_clear_registration,MRS_OT_provenance_generate,MRS_OT_provenance_recolor,MRS_OT_compare_calculate,MRS_OT_compare_display,MRS_OT_provenance_nav,MRS_OT_clone_surface,MRS_OT_extraction_pick_rim,MRS_OT_extraction_activate,MRS_OT_extraction_region,MRS_PT_panel)
def register():
    global _mask_draw,_guide_handler
    _mask_draw=None
    for cls in classes:bpy.utils.register_class(cls)
    bpy.types.Scene.mrs=PointerProperty(type=MRSSettings)
    _guide_handler=bpy.types.SpaceView3D.draw_handler_add(guide_draw,(),'WINDOW','POST_VIEW')
    for handlers in (bpy.app.handlers.undo_post,bpy.app.handlers.redo_post):
        if guide_clear_cache not in handlers: handlers.append(guide_clear_cache)
def unregister():
    global _mask_draw,_guide_handler
    if _guide_handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_guide_handler,'WINDOW'); _guide_handler=None
    for handlers in (bpy.app.handlers.undo_post,bpy.app.handlers.redo_post):
        if guide_clear_cache in handlers: handlers.remove(guide_clear_cache)
    guide_clear_cache()
    if _mask_draw: bpy.types.SpaceView3D.draw_handler_remove(_mask_draw,'WINDOW'); _mask_draw=None
    _mask_sessions.clear()
    clear_projection_preview()
    for h in list(_bridge_preview_handlers): bpy.types.SpaceView3D.draw_handler_remove(h,'WINDOW')
    _bridge_preview_handlers.clear()
    del bpy.types.Scene.mrs
    for cls in reversed(classes):bpy.utils.unregister_class(cls)