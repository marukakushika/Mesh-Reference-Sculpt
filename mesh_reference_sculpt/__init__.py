bl_info={'name':'Mesh Reference Sculpt','author':'Mesh Reference Sculpt contributors','version':(0,18,1),'blender':(4,2,0),'location':'View3D > Sidebar > Reference Sculpt','category':'Sculpt'}
import bpy, numpy as np, json, time
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree
from bpy_extras import view3d_utils as vu
from bpy.props import *
import gpu
from gpu_extras.batch import batch_for_shader

def enum(items): return [(x,x,'') for x in items]
def unit(x): return x/max(np.linalg.norm(x),1e-12)
class MRSSettings(bpy.types.PropertyGroup):
    show_brush_settings: BoolProperty(default=False)
    show_brush: BoolProperty(default=True)
    show_bridge: BoolProperty(default=False)
    show_recon: BoolProperty(default=False)
    show_projection: BoolProperty(default=False)
    show_orientation: BoolProperty(default=False)
    show_debris: BoolProperty(default=False)
    projection_side: EnumProperty(items=[('AUTO','Auto',''),('INNER','Inner',''),('OUTER','Outer','')],default='AUTO')
    extract_overlap_steps: IntProperty(default=3,min=0,max=100,description='Symmetric mask outline rings; invariant under inversion')
    hole_match: FloatProperty(default=.5,min=.000001,precision=4)
    hole_margin: FloatProperty(default=1,min=0,precision=4)
    hole_depth: FloatProperty(default=2,min=0,precision=4)
    purge_upper: FloatProperty(default=2.,min=0,precision=4)
    purge_lower: FloatProperty(default=1.,min=0,precision=4)
    purge_boundary: FloatProperty(default=.15,min=0,precision=4)
    hole_limit_margin: BoolProperty(default=True)
    hole_limit_depth: BoolProperty(default=True)
    limit_depth: BoolProperty(default=True)
    max_depth: FloatProperty(default=5,min=0,precision=4)
    limit_lateral: BoolProperty(default=True)
    max_lateral: FloatProperty(default=5,min=0,precision=4)
    overlap_distance: FloatProperty(default=.5,min=.000001,precision=4,description='World-space distance to base surface')
    base_mask_steps: IntProperty(default=3,min=1,max=100)
    show_mask_region: BoolProperty(default=True)
    mask_radius: IntProperty(default=50,min=1,max=500)
    mask_strength: FloatProperty(default=.8,min=.01,max=1)
    boundary_width: FloatProperty(default=.05,min=.000001)
    projection_search: FloatProperty(name='Search distance',default=2.0,min=.000001,soft_max=20)
    projection_margin_world: FloatProperty(name='Surface margin',default=0.0,soft_min=-5,soft_max=5)
    projection_depth: FloatProperty(name='Depth tolerance',default=.05,min=.000001,soft_max=2,precision=5)
    projection_source: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH')
    projection_target: PointerProperty(type=bpy.types.Object,poll=lambda self,obj: obj.type=='MESH')
    bridge_spacing: FloatProperty(default=.5,min=.00001,soft_max=10,precision=4)
    debris_faces: IntProperty(name='Maximum faces',default=100,min=0)
    debris_area: FloatProperty(name='Maximum world area (0 = disabled)',default=0,min=0)
    debris_all: BoolProperty(name='Keep largest component only',default=False)

    language: EnumProperty(name='Language / 言語',items=[('JA','日本語',''),('EN','English','')],default='JA')
    hole_margin: FloatProperty(name='Projection margin (px)', description='Positive expands, negative shrinks the projected hole outline in viewport pixels', default=0, min=-500, max=500)
    reference: PointerProperty(type=bpy.types.Object)
    brush: EnumProperty(items=enum(['Smooth','Push','Extend','Offset']),default='Smooth')
    surface: EnumProperty(items=enum(['Plane','Quadratic','RBF','Poisson']),default='Quadratic')
    normal: EnumProperty(items=enum(['Nearest','Weighted','PCA','Surface']),default='Weighted')
    smooth: EnumProperty(items=enum(['Laplacian','Taubin','Bilateral','Offset-preserving']),default='Offset-preserving')
    extend: EnumProperty(items=enum(['Distance','Laplacian','ARAP','Edge constraints']),default='Edge constraints')
    depth: EnumProperty(items=enum(['Per vertex','Local mean','Boundary interpolation','Fixed']),default='Per vertex')
    radius: FloatProperty(default=50,min=5,max=300)
    strength: FloatProperty(default=.4,min=.01,max=1)
    reach: FloatProperty(name='Reference radius (scene units)',default=10,min=.00001)
    follow: FloatProperty(default=1,min=0,max=1)
    fixed: FloatProperty(default=0)
    preview: BoolProperty(default=True)
    recon_cell: FloatProperty(name='Cell size (scene units)',default=.5,min=.00001)
    recon_depth: EnumProperty(name='Depth statistic',items=enum(['Median','Mean','Outer','Inner']),default='Outer')
    recon_flip: BoolProperty(name='Reverse upper direction',default=False)
    recon_holes: IntProperty(name='Max enclosed hole cells',default=100,min=0,max=100000)
    recon_smooth: IntProperty(name='Residual smoothing',default=0,min=0,max=20)

class Surface:
    def __init__(self,points,normals,origin,method):
        self.o=np.asarray(origin); self.n=unit(normals.mean(0)); self.u=unit(np.cross(self.n,[1,0,0] if abs(self.n[0])<.8 else [0,1,0])); self.v=np.cross(self.n,self.u)
        self.b=np.array([self.u,self.v,self.n]); q=(points-self.o)@self.b.T; self.scale=max(np.max(np.linalg.norm(q[:,:2],axis=1)),1e-9); q=q/self.scale; self.xy=q[:,:2]; self.method=method
        if method=='Poisson': raise ValueError('Poisson is documented but not implemented in this build')
        if method=='RBF':
            d=np.linalg.norm(self.xy[:,None]-self.xy[None,:],axis=2); K=d*d*np.log(d+1e-12); P=np.c_[np.ones(len(q)),self.xy]; A=np.block([[K+np.eye(len(q))*1e-5,P],[P.T,np.zeros((3,3))]]); self.c=np.linalg.lstsq(A,np.r_[q[:,2],0,0,0],rcond=None)[0]
        else: self.c=np.linalg.lstsq(self.design(self.xy),q[:,2],rcond=None)[0]
    def design(self,xy):
        x,y=xy.T; a=[np.ones(len(x)),x,y]; return np.array(a+([x*x,x*y,y*y] if self.method=='Quadratic' else [])).T
    def height(self,xy):
        if self.method=='RBF':
            d=np.linalg.norm(xy[:,None]-self.xy[None,:],axis=2); return (d*d*np.log(d+1e-12))@self.c[:-3]+np.c_[np.ones(len(xy)),xy]@self.c[-3:]
        return self.design(xy)@self.c
    def project(self,p):
        q=(p-self.o)@self.b.T/self.scale; h=self.height(q[:,:2]); q[:,2]=h; return q@self.b*self.scale+self.o
    def normals(self,p):
        q=(p-self.o)@self.b.T/self.scale; xy=q[:,:2]; e=1e-4; dx=(self.height(xy+[e,0])-self.height(xy-[e,0]))/(2*e); dy=(self.height(xy+[0,e])-self.height(xy-[0,e]))/(2*e); n=np.c_[-dx,-dy,np.ones(len(p))]@self.b; return n/np.linalg.norm(n,axis=1)[:,None]

class MRS_OT_brush(bpy.types.Operator):
    bl_idname='mrs.brush'; bl_label='Reference brush session'; bl_options={'REGISTER','UNDO','BLOCKING'}
    kind: StringProperty(default='Smooth')
    def invoke(self,c,e):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        if not c.object or c.object.mode!='SCULPT':
            self.report({'ERROR'},'スカルプトモードで使用してください'); return {'CANCELLED'}
        if c.object.use_dynamic_topology_sculpting or c.object.data.shape_keys or c.object.data.users>1 or any(m.show_viewport for m in c.object.modifiers):
            self.report({'ERROR'},'Dyntopo・モディファイア・共有メッシュ・シェイプキー非対応'); return {'CANCELLED'}
        c.scene.mrs.brush=self.kind
        self.sculpt_object=c.object
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
            result=self.prepare(c,e)
            if 'RUNNING_MODAL' not in result: self.restore_mode(c)
            return result
        except Exception as ex:
            self.restore_mode(c); self.report({'ERROR'},str(ex)); return {'CANCELLED'}
    def restore_mode(self,c):
        if c.object==self.sculpt_object and c.object.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
    def prepare(self,c,e):
        s=c.scene.mrs; ob=c.object; ref=s.reference
        if not ob or ob.type!='MESH' or not ref or ref.type!='MESH' or ref==ob or ob.mode!='OBJECT': self.report({'ERROR'},'Select target mesh in Object Mode and a different reference mesh'); return {'CANCELLED'}
        if ob.data.users>1 or ob.data.shape_keys: self.report({'ERROR'},'Use single-user mesh without shape keys'); return {'CANCELLED'}
        if s.surface=='Poisson' and (s.brush!='Offset' or s.normal=='Surface') or s.brush=='Extend' and s.extend=='ARAP': self.report({'ERROR'},'Selected method is reserved, not implemented in v0.1'); return {'CANCELLED'}
        self.ob=ob; self.s=s; self.area=c.area; self.region=next(r for r in c.area.regions if r.type=='WINDOW'); self.rv=c.space_data.region_3d; self.mat=ob.matrix_world.copy(); self.inv=self.mat.inverted(); self.orig=np.array([tuple(self.mat@v.co) for v in ob.data.vertices]); self.p=self.orig.copy(); self.adj=[[] for _ in self.p]; counts={}
        for ed in ob.data.edges:
            a,b=ed.vertices; self.adj[a].append(b); self.adj[b].append(a)
        for f in ob.data.polygons:
            for k in f.edge_keys: counts[k]=counts.get(k,0)+1
        self.boundary=set(i for k,v in counts.items() if v==1 for i in k)
        self.mask=np.zeros(len(self.p),dtype=np.float32); attr=ob.data.attributes.get('.sculpt_mask');
        if attr and attr.domain=='POINT': attr.data.foreach_get('value',self.mask)
        self.rp=np.array([tuple(ref.matrix_world@v.co) for v in ref.data.vertices]); nm=ref.matrix_world.to_3x3().inverted().transposed(); self.rn=np.array([tuple((nm@v.normal).normalized()) for v in ref.data.vertices]); self.rtree=KDTree(len(self.rp))
        for i,p in enumerate(self.rp): self.rtree.insert(p,i)
        self.rtree.balance(); self.rbvh=BVHTree.FromPolygons(self.rp.tolist(),[list(f.vertices) for f in ref.data.polygons]); self.rebuild(); self.drag=False; self.undo_stack=[]; self.redo_stack=[]; self.changed=False; self.surface=None; self.mouse=None; self.center=None; self.handle=None
        if not self.begin(e): return {'CANCELLED'}
        self.drag=True
        if self.s.preview: self.handle=bpy.types.SpaceView3D.draw_handler_add(self._draw_preview,(),'WINDOW','POST_VIEW')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def rebuild(self):
        self.bvh=BVHTree.FromPolygons(self.p.tolist(),[list(f.vertices) for f in self.ob.data.polygons]); self.tree=KDTree(len(self.p))
        for i,p in enumerate(self.p): self.tree.insert(p,i)
        self.tree.balance()
    def write(self):
        m=np.array(self.inv); local=self.p@m[:3,:3].T+m[:3,3]; self.ob.data.vertices.foreach_set('co',local.astype(np.float32).ravel()); self.ob.data.update(); self.area.tag_redraw()
    def ray(self,e):
        xy=(e.mouse_x-self.region.x,e.mouse_y-self.region.y); return vu.region_2d_to_origin_3d(self.region,self.rv,xy),vu.region_2d_to_vector_3d(self.region,self.rv,xy)
    def begin(self,e):
        o,d=self.ray(e); hit,_,_,_=self.bvh.ray_cast(o,d)
        if hit is None: self.report({'WARNING'},'対象メッシュにブラシが当たっていません'); return False
        self.center=hit; self.mouse=(e.mouse_x,e.mouse_y); xy=(e.mouse_x-self.region.x,e.mouse_y-self.region.y); r=vu.region_2d_to_location_3d(self.region,self.rv,(xy[0]+self.s.radius,xy[1]),hit); self.radius=max((r-hit).length,1e-9); self.base=self.p.copy(); self.ids=np.array([i for _,i,_ in self.tree.find_range(hit,self.radius)],dtype=int)
        if not len(self.ids): self.report({'WARNING'},'ブラシ範囲内に頂点がありません'); return False
        self.w=np.maximum(0,1-np.linalg.norm(self.base[self.ids]-np.array(hit),axis=1)/self.radius)**2*(1-np.clip(self.mask[self.ids],0,1)); near=self.rtree.find_range(hit,self.s.reach); near=sorted(near,key=lambda x:x[2]);
        if len(near)<6: near=self.rtree.find_n(hit,min(32,len(self.rp)))
        if len(near)<6: self.report({'WARNING'},'参照メッシュの頂点が不足しています'); return False
        if not np.any(self.w>0): self.report({'WARNING'},'ブラシ範囲がマスクで保護されています。マスクを解除してください'); return False
        ix=[i for _,i,_ in near[::max(1,len(near)//160)][:160]]; pts=self.rp[ix]; ns=self.rn[ix]; self.surface=None
        if self.s.brush!='Offset' or self.s.normal=='Surface': self.surface=Surface(pts,ns,hit,self.s.surface)
        if self.s.normal=='Nearest': self.n=np.array(self.rbvh.find_nearest(hit)[1])
        elif self.s.normal=='PCA': self.n=np.linalg.svd(pts-pts.mean(0),full_matrices=False)[2][-1]; self.n*=1 if self.n@ns.mean(0)>=0 else -1
        else: self.n=unit(np.average(ns,axis=0,weights=1/(np.linalg.norm(pts-np.array(hit),axis=1)+self.s.reach*.05)))
        if self.s.normal=='Surface': self.n=self.surface.normals(np.array([hit]))[0]
        if self.s.brush=='Extend' and not any(i in self.boundary for i in self.ids): self.report({'WARNING'},'Start near an open boundary'); return False
        return True
    def step(self,e):
        s=self.s; ids=self.ids; b=self.base[ids]; w=self.w[:,None]; dx=e.mouse_x-self.mouse[0]; dy=e.mouse_y-self.mouse[1]; sign=-1 if e.ctrl else 1; amount=np.clip(dy/s.radius,-2,2)*self.radius*s.strength*sign; surf=self.surface
        if s.brush=='Offset': out=b+amount*w*self.n
        else:
            proj=surf.project(b); n=surf.normals(b); residual=np.sum((b-proj)*n,axis=1); depth=(b-proj)@surf.n
            if s.brush=='Push': out=b-w*s.strength*min(1,float(np.hypot(dx,dy))/s.radius)*sign*residual[:,None]*n*s.follow
            elif s.brush=='Smooth':
                # Smooth residual relative to guide; use full neighborhood including fixed vertices.
                p=self.p.copy(); a=p[ids]; allids=np.unique(np.concatenate([ids]+[np.array(self.adj[i],dtype=int) for i in ids])); vals=(p[allids]-surf.project(p[allids]))@surf.n; lookup=dict(zip(allids,vals)); old=np.array([lookup[i] for i in ids]); avg=[]
                for i in ids:
                    nei=self.adj[i]; vv=np.array([lookup[j] for j in nei]); weights=np.ones(len(vv))
                    if s.smooth=='Bilateral': weights=np.exp(-((vv-lookup[i])/(self.radius*.15+1e-12))**2)
                    avg.append(np.average(vv,weights=weights) if len(vv) and weights.sum()>0 else lookup[i])
                delta=np.array(avg)-old; gain=s.strength*.25
                if s.smooth=='Offset-preserving': delta-=np.sum(delta*self.w)/max(self.w.sum(),1e-12)
                if s.smooth=='Taubin':
                    tmp=dict(lookup); tmp.update(zip(ids,old+gain*self.w*delta)); second=np.array([np.mean([tmp[j] for j in self.adj[i]])-tmp[i] if self.adj[i] else 0 for i in ids]); delta=delta-.53*second
                out=a+w*gain*delta[:,None]*surf.n*s.follow
            else:
                xy=(e.mouse_x-self.region.x,e.mouse_y-self.region.y); start=(self.mouse[0]-self.region.x,self.mouse[1]-self.region.y); move=np.array(vu.region_2d_to_location_3d(self.region,self.rv,xy,self.center)-vu.region_2d_to_location_3d(self.region,self.rv,start,self.center)); move-=surf.n*(move@surf.n); disp=w*move*s.strength
                if s.extend in {'Laplacian','Edge constraints'}:
                    index={v:k for k,v in enumerate(ids)}; fixed=np.array([i in self.boundary for i in ids]);
                    for _ in range(4):
                        new=disp.copy()
                        for k,i in enumerate(ids):
                            if not fixed[k] and self.adj[i]: new[k]=.5*disp[k]+.5*np.mean([disp[index[j]] if j in index else np.zeros(3) for j in self.adj[i]],axis=0)*self.w[k]
                        disp=new
                raw=b+disp; target=depth.copy()
                if s.depth=='Fixed': target[:]=s.fixed
                elif s.depth=='Local mean': target[:]=np.average(depth,weights=np.maximum(self.w,1e-12))
                elif s.depth=='Boundary interpolation':
                    bi=np.array([k for k,i in enumerate(ids) if i in self.boundary]);
                    for k in range(len(ids)):
                        if k not in bi and len(bi):
                            ww=1/(np.linalg.norm(b[bi]-b[k],axis=1)+1e-9); target[k]=np.average(depth[bi],weights=ww)
                desired=surf.project(raw)+target[:,None]*surf.n; out=raw+(desired-raw)*s.follow*np.minimum(1,w*4)
                if s.extend=='Edge constraints':
                    # Backtrack to limit edge stretch locally.
                    index={v:k for k,v in enumerate(ids)}; factor=1.
                    for _ in range(8):
                        trial=b+(out-b)*factor; valid=True
                        for k,i in enumerate(ids):
                            for j in self.adj[i]:
                                q=trial[index[j]] if j in index else self.base[j]; length=np.linalg.norm(self.base[i]-self.base[j]); ratio=np.linalg.norm(trial[k]-q)/max(length,1e-12)
                                if ratio<.5 or ratio>2: valid=False; break
                            if not valid:break
                        if valid:break
                        factor*=.5
                    out=b+(out-b)*factor if valid else b
        out[self.w<=0]=b[self.w<=0]; self.p[ids]=out; self.write(); self.changed=True
    def _draw_preview(self):
        if not self.s.preview or self.surface is None:return
        sf=self.surface; t=np.linspace(-self.radius,self.radius,13); lines=[]
        for x in t:
            for swap in (False,True):
                p=np.array([sf.o+sf.u*(y if swap else x)+sf.v*(x if swap else y) for y in t]); p=sf.project(p)
                for a,b in zip(p[:-1],p[1:]): lines.extend([a,b])
        shader=gpu.shader.from_builtin('UNIFORM_COLOR'); batch=batch_for_shader(shader,'LINES',{'pos':lines}); gpu.state.blend_set('ALPHA'); shader.bind(); shader.uniform_float('color',(.15,.65,1,.55)); batch.draw(shader); gpu.state.blend_set('NONE')
    def finish(self,c,cancel=False):
        cancel=cancel or np.array_equal(self.p,self.orig)
        if cancel:self.p=self.orig; self.write()
        if self.handle is not None: bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW'); self.handle=None
        self.restore_mode(c); self.area.tag_redraw(); return {'CANCELLED'} if cancel else {'FINISHED'}
    def record_stroke(self):
        ids=self.ids.copy()
        before=self.base[ids].copy(); after=self.p[ids].copy()
        if np.array_equal(before,after): return
        self.undo_stack.append((ids,before,after)); self.redo_stack.clear()
        # Bound history memory, keeping at least the newest stroke.
        while len(self.undo_stack)>1 and (len(self.undo_stack)>50 or sum(sum(a.nbytes for a in item) for item in self.undo_stack)>128*1024*1024):
            self.undo_stack.pop(0)
    def history_step(self,redo=False):
        if self.drag:
            self.p[self.ids]=self.base[self.ids]; self.drag=False
            self.write(); self.rebuild()
            if not redo: return
        source=self.redo_stack if redo else self.undo_stack
        dest=self.undo_stack if redo else self.redo_stack
        if not source: return
        item=source.pop(); ids,before,after=item
        self.p[ids]=after if redo else before
        dest.append(item); self.surface=None; self.write(); self.rebuild()
    def modal(self,c,e):
        try:
            if e.type in {'ESC','RIGHTMOUSE'} or (e.type=='Z' and e.ctrl and e.value=='PRESS' and not e.shift): return self.finish(c,True)
            if e.type=='LEFTMOUSE' and e.value=='RELEASE': return self.finish(c)
            if e.type=='MOUSEMOVE': self.step(e)
            return {'RUNNING_MODAL'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return self.finish(c,True)

class MRS_OT_reconstruct(bpy.types.Operator):
    bl_idname='mrs.reconstruct'
    bl_label='Build surface preview'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        ob=c.object
        sculpt=bool(ob and ob.mode=='SCULPT')
        if sculpt and ob.use_dynamic_topology_sculpting:
            self.report({'ERROR'},'Dyntopoを解除してください'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo: return {'CANCELLED'}
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            return self.rebuild_mask(c)
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
    def rebuild_mask(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        ob=c.object; s=c.scene.mrs; ref=s.reference
        if not ob or ob.type!='MESH' or ob.mode!='OBJECT' or not ref or ref==ob or ref.type!='MESH':
            self.report({'ERROR'},'Select target mesh in Object Mode and a separate reference'); return {'CANCELLED'}
        if ob.data.users>1 or ob.data.shape_keys:
            self.report({'ERROR'},'共有メッシュ・シェイプキー非対応'); return {'CANCELLED'}
        mask=ob.data.attributes.get('.sculpt_mask')
        if not mask or mask.domain!='POINT' or mask.data_type!='FLOAT':
            self.report({'ERROR'},'先にマスクしてください'); return {'CANCELLED'}
        values=np.empty(len(ob.data.vertices),dtype=np.float32)
        mask.data.foreach_get('value',values)
        ids=np.flatnonzero(values>=.5).tolist()
        if len(ids)<6:
            self.report({'ERROR'},'マスク内に6頂点以上必要です'); return {'CANCELLED'}
        p=np.array([tuple(ob.matrix_world@ob.data.vertices[i].co) for i in ids])
        origin=p.mean(0); cell=s.recon_cell
        rp=np.array([tuple(ref.matrix_world@v.co) for v in ref.data.vertices])
        if len(rp)<6: return {'CANCELLED'}
        tree=KDTree(len(rp))
        for i,q in enumerate(rp): tree.insert(q,i)
        tree.balance()
        near=tree.find_n(Vector(origin),min(160,len(rp)))
        ix=[i for _,i,_ in near]
        nm=ref.matrix_world.to_3x3().inverted().transposed()
        rn=np.array([tuple((nm@ref.data.vertices[i].normal).normalized()) for i in ix])
        try:
            sf=Surface(rp[ix],rn,origin,'Quadratic')
            if np.linalg.norm(sf.n)<.5: raise ValueError('Inconsistent reference normals')
            if s.recon_flip:
                sf=Surface(rp[ix],-rn,origin,'Quadratic')
            q=(p-origin)@sf.b.T
            base=sf.height(q[:,:2]/sf.scale)*sf.scale
            residual=q[:,2]-base
            buckets={}
            for xy,z in zip(q[:,:2],residual):
                k=tuple(np.floor(xy/cell).astype(int)); buckets.setdefault(k,[]).append(float(z))
            if len(buckets)>200000: raise ValueError('Too many cells; increase cell size')
            reducer={'Median':np.median,'Mean':np.mean,'Outer':np.max,'Inner':np.min}[s.recon_depth]
            heights={k:float(reducer(v)) for k,v in buckets.items()}
            # Find enclosed empty components; never extrapolate outside the occupied footprint.
            if s.recon_holes and heights:
                from collections import deque
                xs,ys=zip(*heights); x0,x1=min(xs)-1,max(xs)+1; y0,y1=min(ys)-1,max(ys)+1
                if (x1-x0+1)*(y1-y0+1)>1000000: raise ValueError('Grid too large; increase cell size')
                empty={(x,y) for x in range(x0,x1+1) for y in range(y0,y1+1) if (x,y) not in heights}
                steps=((1,0),(-1,0),(0,1),(0,-1))
                while empty:
                    start=empty.pop(); component=[start]; queue=deque([start]); border=set(); exterior=False
                    while queue:
                        x,y=queue.popleft()
                        if x in (x0,x1) or y in (y0,y1): exterior=True
                        for dx,dy in steps:
                            k=(x+dx,y+dy)
                            if k in empty: empty.remove(k); queue.append(k); component.append(k)
                            elif k in heights: border.add(k)
                    if exterior or len(component)>s.recon_holes or not border: continue
                    known=heights; initial=float(np.mean([heights[k] for k in border]))
                    values={k:initial for k in component}
                    for _ in range(200):
                        new={k:float(np.mean([values.get((k[0]+dx,k[1]+dy),known.get((k[0]+dx,k[1]+dy),values[k])) for dx,dy in steps])) for k in component}
                        delta=max(abs(new[k]-values[k]) for k in component); values=new
                        if delta<cell*1e-5: break
                    heights.update(values)
            for _ in range(s.recon_smooth):
                heights={k:.5*z+.5*np.mean([heights.get((k[0]+dx,k[1]+dy),z) for dx,dy in ((1,0),(-1,0),(0,1),(0,-1))]) for k,z in heights.items()}
            keys=sorted(heights); index={k:i for i,k in enumerate(keys)}
            xy=(np.array(keys,dtype=float)+.5)*cell
            z=sf.height(xy/sf.scale)*sf.scale+np.array([heights[k] for k in keys])
            verts=np.c_[xy,z]@sf.b+origin
            faces=[]
            for x,y in keys:
                a=(x,y); b=(x+1,y); d=(x,y+1); e=(x+1,y+1)
                for tri in ((a,b,e),(a,e,d)):
                    if all(k in index for k in tri): faces.append(tuple(index[k] for k in tri))
            if not faces: raise ValueError('No connected triangles; increase cell size or select a denser patch')
            used=sorted(set(i for f in faces for i in f)); remap={i:j for j,i in enumerate(used)}
            import bmesh
            bm=bmesh.new()
            try:
                bm.from_mesh(ob.data); bm.verts.index_update()
                remove=[f for f in bm.faces if all(values[v.index]>=.5 for v in f.verts)]
                if not remove: raise ValueError('マスク内に完全に含まれる面がありません')
                # Preserve the unmasked side of the boundary.
                oldverts={v for f in remove for v in f.verts}
                bmesh.ops.delete(bm,geom=remove,context='FACES_ONLY')
                loose=[v for v in oldverts if v.is_valid and not v.link_faces]
                if loose: bmesh.ops.delete(bm,geom=loose,context='VERTS')
                inv=ob.matrix_world.inverted()
                nv=[bm.verts.new(inv@Vector(verts[k])) for k in used]
                layer=bm.verts.layers.float.get('.sculpt_mask')
                if layer:
                    for v in nv: v[layer]=1.0
                for f in faces: bm.faces.new([nv[remap[k]] for k in f])
                bm.normal_update()
                bm.to_mesh(ob.data); ob.data.update(); ob.update_tag()
            finally:
                bm.free()
            self.report({'INFO'},f'マスク面を置換 / Replaced with {len(faces)} triangles')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}



projection_preview={}
def clear_projection_preview():
    h=projection_preview.pop('handle',None)
    if h is not None: bpy.types.SpaceView3D.draw_handler_remove(h,'WINDOW')

class MRS_OT_projection_clear(bpy.types.Operator):
    bl_idname='mrs.projection_clear'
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
    bl_label='Detect boundaries / 穴の境界を検出'
    def execute(self,c):
        ref=c.scene.mrs.projection_source
        if not ref or ref.type!='MESH' or ref.mode!='OBJECT':
            self.report({'ERROR'},'投影元をオブジェクトモードにしてください / Source must be in Object Mode'); return {'CANCELLED'}
        clear_projection_preview()
        loops=boundary_loops(ref.data)
        if not loops:
            self.report({'WARNING'},'閉じた境界がありません / No closed boundaries'); return {'CANCELLED'}
        lines=[]
        for loop in loops:
            for x,y in zip(loop,loop[1:]+loop[:1]):
                lines.extend([ref.matrix_world@ref.data.vertices[x].co,ref.matrix_world@ref.data.vertices[y].co])
        area=c.area
        def draw():
            if bpy.context.area!=area: return
            sh=gpu.shader.from_builtin('UNIFORM_COLOR'); sh.bind()
            sh.uniform_float('color',(1,.35,.05,1))
            gpu.state.depth_test_set('LESS_EQUAL')
            try: batch_for_shader(sh,'LINES',{'pos':lines}).draw(sh)
            finally: gpu.state.depth_test_set('NONE')
        projection_preview['handle']=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_VIEW')
        area.tag_redraw()
        self.report({'INFO'},f'閉じた境界 / Closed boundaries: {len(loops)}')
        return {'FINISHED'}

class MRS_OT_add_seed(bpy.types.Operator):
    bl_idname='mrs.add_seed'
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

class MRS_OT_mask_history(bpy.types.Operator):
    bl_idname='mrs.mask_history'
    bl_label='Mask undo / redo'
    redo: BoolProperty(default=False)
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob: return {'CANCELLED'}
        d=_mask_sessions.get(ob.as_pointer())
        if not d: return {'CANCELLED'}
        src=d['redo' if self.redo else 'history']; dst=d['history' if self.redo else 'redo']
        if not src: return {'CANCELLED'}
        ids,before,after=src.pop(); d['values'][ids]=after if self.redo else before; dst.append((ids,before,after)); d['dirty']=True
        c.area.tag_redraw(); return {'FINISHED'}

class MRS_OT_mask_brush(bpy.types.Operator):
    bl_idname='mrs.mask_brush'
    bl_label='Restricted mask brush'
    def invoke(self,c,e):
        ob=c.scene.mrs.projection_target
        if not ob or ob!=c.object or ob.mode!='SCULPT' or ob.use_dynamic_topology_sculpting or any(m.show_viewport for m in ob.modifiers): return {'CANCELLED'}
        self.ob=ob; self.area=c.area; self.region=next(r for r in c.area.regions if r.type=='WINDOW'); self.rv=c.space_data.region_3d
        self.d=mask_session(ob); self.allowed=self.d['allowed'] if ob.get('mrs_clip_on') and ob.data.attributes.get('mrs_clip_allowed') else np.ones(len(self.d['values']),dtype=bool)
        self.tree=self.d['tree']; self.values=self.d['values']; self.before={}
        self.radius=c.scene.mrs.mask_radius; self.strength=c.scene.mrs.mask_strength
        self.dab(c,e); c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def dab(self,c,e):
        x=e.mouse_x-self.region.x; y=e.mouse_y-self.region.y
        if not (0<=x<self.region.width and 0<=y<self.region.height): return
        inv=self.ob.matrix_world.inverted()
        ro=vu.region_2d_to_origin_3d(self.region,self.rv,(x,y)); rd=vu.region_2d_to_vector_3d(self.region,self.rv,(x,y))
        hit,loc,_,_=self.ob.ray_cast(inv@ro,(inv.to_3x3()@rd).normalized())
        if not hit: return
        world=self.ob.matrix_world@loc
        edge=vu.region_2d_to_location_3d(self.region,self.rv,(x+self.radius,y),world)
        radius=max((inv@edge-loc).length,1e-9)
        for _,i,d in self.tree.find_range(loc,radius):
            if not self.allowed[i]: continue
            self.before.setdefault(i,float(self.values[i]))
            weight=self.strength*max(0,1-d/radius)
            self.values[i]=np.clip(self.values[i]+(-weight if e.ctrl else weight),0,1)
        self.d['dirty']=True
        self.area.tag_redraw()

    def modal(self,c,e):
        if e.type=='ESC':
            for i,v in self.before.items(): self.values[i]=v
            self.d['dirty']=True; self.area.tag_redraw(); return {'CANCELLED'}
        if e.type=='MOUSEMOVE': self.dab(c,e); return {'RUNNING_MODAL'}
        if e.type=='LEFTMOUSE' and e.value=='RELEASE':
            if not self.before: return {'CANCELLED'}
            ids=np.array(list(self.before),dtype=np.int32); before=np.array(list(self.before.values()),dtype=np.float32)
            self.d['history'].append((ids,before,self.values[ids].copy())); self.d['history']=self.d['history'][-50:]; self.d['redo'].clear()
            return {'FINISHED'}
        return {'RUNNING_MODAL'}

class MRS_OT_mask_tool(bpy.types.Operator):
    bl_idname='mrs.mask_tool'
    bl_label='Select restricted mask brush'
    def execute(self,c):
        if not c.object or c.object.mode!='SCULPT': return {'CANCELLED'}
        return bpy.ops.wm.tool_set_by_id(name='mrs.restricted_mask')

class MRS_WST_mask(bpy.types.WorkSpaceTool):
    bl_space_type='VIEW_3D'
    bl_context_mode='SCULPT'
    bl_idname='mrs.restricted_mask'
    bl_label='Restricted Mask'
    bl_description='Paint only allowed vertices; Ctrl erases'
    bl_icon='ops.generic.select_circle'
    bl_keymap=(('mrs.mask_brush',{'type':'LEFTMOUSE','value':'PRESS'},None),('mrs.mask_brush',{'type':'LEFTMOUSE','value':'PRESS','ctrl':True},None),('mrs.mask_history',{'type':'Z','value':'PRESS','ctrl':True},None),('mrs.mask_history',{'type':'Z','value':'PRESS','ctrl':True,'shift':True},{'properties':[('redo',True)]}))

class MRS_OT_boundary_curve(bpy.types.Operator):
    bl_idname='mrs.boundary_curve'
    bl_label='Create boundary display'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        s=c.scene.mrs; ref=s.projection_source
        if not ref or ref.mode!='OBJECT': return {'CANCELLED'}
        loops=boundary_loops(ref.data)
        if not loops: return {'CANCELLED'}
        curve=bpy.data.curves.new('Mask boundary','CURVE'); curve.dimensions='3D'; curve.bevel_depth=s.boundary_width; curve.bevel_resolution=1
        for loop in loops:
            spline=curve.splines.new('POLY'); spline.points.add(len(loop)-1)
            for p,i in zip(spline.points,loop): p.co=(*tuple(ref.matrix_world@ref.data.vertices[i].co),1)
            spline.use_cyclic_u=True
        ob=bpy.data.objects.new('Mask boundary',curve); c.collection.objects.link(ob); ob.show_in_front=True; ob.color=(1,.35,.05,1)
        ob['mrs_boundary_display']=True
        return {'FINISHED'}

class MRS_OT_base_mask(bpy.types.Operator):
    bl_idname='mrs.base_mask'
    bl_label='Base mesh mask preparation'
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
                if not ref or ref==ob or ref.mode!='OBJECT': raise ValueError('ベースのマスク作成後、作業メッシュを選択してください')
                base_mask=ref.data.attributes.get('.sculpt_mask')
                if not base_mask: raise ValueError('先にベースメッシュのマスクを作成してください')
                mv=np.empty(len(ref.data.vertices),dtype=np.float32); base_mask.data.foreach_get('value',mv)
                if not np.any(mv>=.5): raise ValueError('ベースマスクが空です')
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
            if not len(ref.data.loop_triangles): raise ValueError('ベースメッシュに面がありません')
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
    bl_label='Limit mask using reference hole boundaries'
    bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        self._work=self._process(c)
        self._timer=c.window_manager.event_timer_add(.01,window=c.window)
        c.window_manager.progress_begin(0,100)
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}
    def _finish(self,c):
        c.window_manager.event_timer_remove(self._timer)
        c.window_manager.progress_end()
        c.workspace.status_text_set(None)
        if c.area: c.area.tag_redraw()
    def modal(self,c,event):
        if event.type=='ESC':
            self._work.close()
            self._finish(c)
            self.report({'INFO'},'処理を中断しました')
            return {'CANCELLED'}
        if event.type!='TIMER': return {'RUNNING_MODAL'}
        try:
            progress,label=next(self._work)
            c.window_manager.progress_update(progress)
            c.workspace.status_text_set(f'{label} | Esc: Cancel')
            if c.area: c.area.tag_redraw()
            return {'RUNNING_MODAL'}
        except StopIteration as done:
            self._finish(c)
            return done.value or {'CANCELLED'}
        except Exception as ex:
            self._finish(c)
            self.report({'ERROR'},str(ex))
            return {'CANCELLED'}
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
    bl_label='Exclude mask over existing surface'
    bl_options={'REGISTER','UNDO'}
    execute=MRS_OT_hole_limit.execute
    modal=MRS_OT_hole_limit.modal
    _finish=MRS_OT_hole_limit._finish
    def _process(self,c):
        s=c.scene.mrs; ref=s.projection_source; ob=s.projection_target
        if not ref or not ob or ref==ob or ref.type!='MESH' or ob.type!='MESH' or c.object!=ob or ref.mode!='OBJECT' or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'Select separate reference and target meshes; disable Dyntopo'); return {'CANCELLED'}
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Enable Global Undo'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data; mask=mesh.attributes.get('.sculpt_mask')
            if not mask: raise ValueError('Create a mask first')
            values=np.empty(len(mesh.vertices),dtype=np.float32)
            mask.data.foreach_get('value',values)
            ids=np.flatnonzero(values>=.5)
            yield 5,'Building reference BVH'
            rm=ref.data; rm.calc_loop_triangles()
            verts=[ref.matrix_world@v.co for v in rm.vertices]
            tris=[tuple(t.vertices) for t in rm.loop_triangles]
            if not tris: raise ValueError('Reference has no faces')
            tree=BVHTree.FromPolygons(verts,tris,all_triangles=True)
            width=s.purge_boundary; upper=s.purge_upper; lower=s.purge_lower
            segments=[]; kd=None; maxhalf=0.
            if width>0:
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
            removed=0; reach=max(upper,lower)
            eps=max(1e-7,reach*1e-6)
            for j,k in enumerate(ids):
                if j%2000==0: yield 10+85*j/max(1,len(ids)),f'Checking existing surface {j}/{len(ids)}'
                p=ob.matrix_world@mesh.vertices[int(k)].co
                q,n,idx,d=tree.find_nearest(p,reach+eps)
                if q is None or n.length_squared==0: continue
                # Require a perpendicular projection onto a real triangle, not just proximity to a rim.
                delta=p-q; signed=delta.dot(n)
                if (delta-n*signed).length>eps: continue
                if signed>upper+eps or signed< -lower-eps: continue
                protected=False
                if kd:
                    for _,i,_ in kd.find_range(q,width+maxhalf):
                        x,y=segments[i]; v=y-x
                        t=max(0.,min(1.,(q-x).dot(v)/v.length_squared)) if v.length_squared else 0.
                        if (q-(x+v*t)).length<=width:
                            protected=True; break
                if protected: continue
                values[int(k)]=0.; removed+=1
            yield 98,'Applying mask'
            mask.data.foreach_set('value',values)
            mesh.update(); ob.update_tag()
            self.report({'INFO'},f'Excluded {removed} masked vertices')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')

class MRS_OT_native_mask_adjust(bpy.types.Operator):
    bl_idname='mrs.native_mask_adjust'
    bl_label='Adjust protection mask'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[(k,k,'') for k in ('GROW','SHRINK','INVERT')])
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob or c.object!=ob or ob.mode!='SCULPT' or ob.use_dynamic_topology_sculpting:
            self.report({'ERROR'},'作業メッシュをスカルプトモードにしてください'); return {'CANCELLED'}
        if self.action=='INVERT': return bpy.ops.paint.mask_flood_fill(mode='INVERT')
        for _ in range(c.scene.mrs.base_mask_steps):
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
    bl_label='Review extraction visibility'
    bl_options={'REGISTER','UNDO'}
    action: EnumProperty(items=[(k,k,'') for k in ('MASKED','UNMASKED','SHOW')])
    def execute(self,c):
        ob=c.scene.mrs.projection_target
        if not ob or c.object!=ob or ob.mode not in {'OBJECT','SCULPT'} or ob.data.users>1 or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'作業メッシュを選択してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mesh=ob.data
            hidden=np.zeros(len(mesh.polygons),dtype=bool)
            hv=np.zeros(len(mesh.vertices),dtype=bool)
            if self.action!='SHOW':
                mask=mesh.attributes.get('.sculpt_mask')
                if not mask: raise ValueError('先にマスクを生成してください')
                values=np.empty(len(mesh.vertices),dtype=np.float32); mask.data.foreach_get('value',values)
                selected=(values>=.5 if self.action=='MASKED' else values<.5)|mask_outline_band(mesh,values,c.scene.mrs.extract_overlap_steps)
                allowed=clip_read(mesh,'mrs_distance_allowed',len(values)) if mesh.attributes.get('mrs_distance_allowed') else np.ones(len(values),dtype=bool)
                selected &= allowed
                hv[:]=True
                for f in mesh.polygons:
                    ids=list(f.vertices)
                    keep=any(selected[i] for i in ids) and all(allowed[i] for i in ids)
                    hidden[f.index]=not keep
                    if keep: hv[ids]=False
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
    bl_label='Extract mesh with outline band'
    bl_options={'REGISTER','UNDO'}
    masked: BoolProperty(default=False)
    def execute(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        import bmesh
        ob=c.scene.mrs.projection_target
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'} or (ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting):
            self.report({'ERROR'},'投影先を指定し、ダイナミックトポロジーを解除してください'); return {'CANCELLED'}
        if c.object!=ob or c.object.mode not in {'OBJECT','SCULPT'}:
            self.report({'ERROR'},'編集モードを終了してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; bm=bmesh.new(); newmesh=None; newob=None
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mask=ob.data.attributes.get('.sculpt_mask')
            if not mask or mask.domain!='POINT' or mask.data_type!='FLOAT': raise ValueError('先に保護マスクを作成してください')
            values=np.empty(len(ob.data.vertices),dtype=np.float32); mask.data.foreach_get('value',values)
            selected=values>=.5 if self.masked else values<.5
            # Recompute from current mask, so manual edits and inversion are safe.
            band=mask_outline_band(ob.data,values,c.scene.mrs.extract_overlap_steps)
            selected |= band
            if ob.data.attributes.get('mrs_distance_allowed'):
                selected &= clip_read(ob.data,'mrs_distance_allowed',len(selected))
            bm.from_mesh(ob.data); bm.verts.index_update()
            # Keep every original face touching the expanded selection.
            allowed=clip_read(ob.data,'mrs_distance_allowed',len(selected)) if ob.data.attributes.get('mrs_distance_allowed') else np.ones(len(selected),dtype=bool)
            remove=[f for f in bm.faces if not any(selected[v.index] for v in f.verts) or not all(allowed[v.index] for v in f.verts)]
            if remove: bmesh.ops.delete(bm,geom=remove,context='FACES_ONLY')
            bmesh.ops.delete(bm,geom=[v for v in bm.verts if not v.link_faces],context='VERTS')
            if not bm.faces: raise ValueError('保護されていない面がありません')
            newmesh=bpy.data.meshes.new(ob.data.name+'_Extract')
            for mat in ob.data.materials: newmesh.materials.append(mat)
            bm.to_mesh(newmesh)
            for name in ('.sculpt_mask','mrs_outline_band','mrs_distance_allowed','mrs_hole_input'):
                attr=newmesh.attributes.get(name)
                if attr: newmesh.attributes.remove(attr)
            newmesh.update()
            newob=bpy.data.objects.new(ob.name+'_Extract',newmesh)
            c.collection.objects.link(newob); newob.matrix_world=ob.matrix_world.copy()
            self.report({'INFO'},f'抽出 / Extracted: {len(newmesh.polygons)} faces')
            return {'FINISHED'}
        except Exception as ex:
            if newob: bpy.data.objects.remove(newob,do_unlink=True)
            if newmesh and not newmesh.users: bpy.data.meshes.remove(newmesh)
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            bm.free()
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')

class MRS_OT_orient_mask(bpy.types.Operator):
    bl_idname='mrs.orient_mask'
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
        self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d
        self.area.header_text_set('表にしたい側からマスク内をクリック / Esc: cancel')
        c.window_manager.modal_handler_add(self); return {'RUNNING_MODAL'}
    def modal(self,c,e):
        if e.type=='ESC':
            self.area.header_text_set(None); return {'CANCELLED'}
        if e.type!='LEFTMOUSE' or e.value!='PRESS': return {'PASS_THROUGH'}
        xy=(e.mouse_x-self.region.x,e.mouse_y-self.region.y)
        if not (0<=xy[0]<self.region.width and 0<=xy[1]<self.region.height): return {'PASS_THROUGH'}
        import bmesh
        ob=self.ob; sculpt=ob.mode=='SCULPT'; bm=bmesh.new()
        try:
            if c.object!=ob: raise ValueError('対象メッシュが変更されました')
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            mask=ob.data.attributes.get('.sculpt_mask')
            values=np.empty(len(ob.data.vertices),dtype=np.float32)
            mask.data.foreach_get('value',values)
            bm.from_mesh(ob.data); bm.verts.index_update(); bm.faces.index_update(); bm.faces.ensure_lookup_table()
            allowed={f for f in bm.faces if all(values[v.index]>=.5 for v in f.verts)}
            if not allowed: raise ValueError('マスク内に完全に含まれる面がありません')
            direction=vu.region_2d_to_vector_3d(self.region,self.rv,xy)
            origin=vu.region_2d_to_origin_3d(self.region,self.rv,xy)
            inv=ob.matrix_world.inverted()
            tree=BVHTree.FromBMesh(bm)
            hit,_,idx,_=tree.ray_cast(inv@origin,(inv.to_3x3()@direction).normalized())
            if idx is None or bm.faces[idx] not in allowed: raise ValueError('マスク内の面をクリックしてください')
            seed=bm.faces[idx]
            bm.normal_update()
            # Compare actual world-space polygon winding with the direction
            # toward the viewer, not the incoming ray or a stale normal.
            toward=-direction.normalized()
            def facing(f):
                p=[ob.matrix_world@v.co for v in f.verts]
                n=Vector((0,0,0))
                for i in range(1,len(p)-1): n+=(p[i]-p[0]).cross(p[i+1]-p[0])
                return n.normalized().dot(toward) if n.length>1e-15 else 0.0
            def flip_for_view(f):
                return facing(f)<0
            if abs(facing(seed))<1e-5: raise ValueError('面を斜めからではなく、表にしたい側からクリックしてください')
            remaining=set(allowed); flips=set()
            while remaining:
                root=seed if seed in remaining else max(remaining,key=lambda f:abs(facing(f)))
                state={root:flip_for_view(root)}; remaining.remove(root); stack=[root]
                while stack:
                    f=stack.pop()
                    for edge in f.edges:
                        if len(edge.link_faces)!=2: continue
                        g=next(x for x in edge.link_faces if x!=f)
                        if g not in allowed: continue
                        lf=next(l for l in f.loops if l.edge==edge)
                        lg=next(l for l in g.loops if l.edge==edge)
                        wanted=state[f] != (lf.vert==lg.vert)
                        if g in state:
                            if state[g]!=wanted: raise ValueError('面の向きに矛盾があります。範囲を小さくしてください')
                            continue
                        if g not in remaining: continue
                        state[g]=wanted; remaining.remove(g); stack.append(g)
                flips.update(f for f,v in state.items() if v)
            if flips:
                bmesh.ops.reverse_faces(bm,faces=list(flips))
                bm.normal_update()
            if facing(seed)<=0: raise ValueError('表面方向の検証に失敗しました。変更は保存していません')
            if flips:
                bm.to_mesh(ob.data); ob.data.update(); ob.update_tag()
            c.space_data.overlay.show_overlays=True
            c.space_data.overlay.show_face_orientation=True
            self.report({'INFO'},f'反転した面 / Flipped faces: {len(flips)}')
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex)); return {'CANCELLED'}
        finally:
            bm.free()
            if sculpt and ob.mode=='OBJECT': bpy.ops.object.mode_set(mode='SCULPT')
            self.area.header_text_set(None)

class MRS_OT_debris(bpy.types.Operator):
    bl_idname='mrs.debris'
    bl_label='Floating debris'
    bl_options={'REGISTER','UNDO'}
    remove: BoolProperty(default=False)
    def execute(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        import bmesh
        ob=c.object; s=c.scene.mrs
        if not ob or ob.type!='MESH' or ob.mode not in {'OBJECT','SCULPT'} or ob==s.reference or ob.data.users>1 or ob.data.shape_keys:
            self.report({'ERROR'},'Select a single-user target mesh without shape keys / 対象メッシュを選択してください'); return {'CANCELLED'}
        if ob.mode=='SCULPT' and ob.use_dynamic_topology_sculpting:
            self.report({'ERROR'},'Disable Dyntopo first / ダイナミックトポロジーを解除してください'); return {'CANCELLED'}
        sculpt=ob.mode=='SCULPT'; bm=bmesh.new()
        try:
            if sculpt: bpy.ops.object.mode_set(mode='OBJECT')
            bm.from_mesh(ob.data)
            bm.verts.index_update()
            remaining=set(bm.verts); components=[]
            while remaining:
                v=remaining.pop(); group=[v]; stack=[v]; faces=set()
                while stack:
                    v=stack.pop(); faces.update(v.link_faces)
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
                if i==main: continue
                if s.debris_all or (len(fs)<=s.debris_faces and (s.debris_area==0 or sum(area(f) for f in fs)<=s.debris_area)):
                    candidates.extend(vs)
            ids=sorted(v.index for v in candidates)
            import hashlib
            signature=hashlib.sha256(repr((len(bm.verts),len(bm.edges),len(bm.faces),ids,s.debris_faces,s.debris_area,s.debris_all)).encode()).hexdigest()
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

class MRS_OT_export(bpy.types.Operator):
    bl_idname='mrs.export'; bl_label='Export settings JSON'; filepath:StringProperty(subtype='FILE_PATH')
    def invoke(self,c,e):self.filepath='mesh_reference_settings.json'; c.window_manager.fileselect_add(self); return {'RUNNING_MODAL'}
    def execute(self,c):
        s=c.scene.mrs; data={k:getattr(s,k) for k in ['brush','surface','normal','smooth','extend','depth','radius','strength','reach','follow','fixed','preview','recon_cell','recon_depth','recon_flip','recon_holes','recon_smooth','hole_margin']}; data.update(version='0.8.5',reference=s.reference.name if s.reference else None,target=c.object.name if c.object else None)
        with open(self.filepath,'w',encoding='utf8') as f:json.dump(data,f,indent=2,ensure_ascii=False)
        return {'FINISHED'}
class MRS_PT_panel(bpy.types.Panel):
    bl_label='Mesh Reference Sculpt'; bl_idname='MRS_PT_panel'; bl_space_type='VIEW_3D'; bl_region_type='UI'; bl_category='Reference Sculpt'
    def draw(self,c):
        l=self.layout; s=c.scene.mrs
        l.prop(s,'language',expand=True)
        ja=s.language=='JA'
        labels={"reference":"参照メッシュ","brush":"ブラシ","radius":"ブラシ半径","strength":"強さ","reach":"参照先を探す半径","follow":"追従の強さ","preview":"曲面プレビュー","surface":"曲面計算","normal":"法線計算","smooth":"滑らかにする方法","extend":"延長方式","depth":"深さを保つ方法","fixed":"固定深さ","recon_cell":"セルサイズ","recon_depth":"深さの計算方法","recon_smooth":"深さのばらつきを滑らかにする","recon_flip":"表裏反転","recon_holes":"穴埋め最大セル数","hole_margin":"投影範囲の拡大・縮小（px）"}
        choices={"Smooth":"平滑化","Push":"凹凸補正","Extend":"境界延長","Offset":"法線移動","Plane":"平面","Quadratic":"二次曲面","RBF":"RBF曲面","Poisson":"ポアソン（未実装）","Nearest":"最も近い点","Weighted":"重み付き平均","PCA":"主成分分析","Surface":"推定曲面","Laplacian":"ラプラシアン","Taubin":"Taubin","Bilateral":"バイラテラル","Offset-preserving":"距離を保つ","Distance":"距離による重み付け","ARAP":"ARAP（未実装）","Edge constraints":"辺の長さを保つ","Per vertex":"頂点ごと","Local mean":"周辺の平均","Boundary interpolation":"境界から補間","Fixed":"固定","Median":"中央値","Mean":"平均","Outer":"最外面","Inner":"最内面"}
        def tr(en,jp): return jp if ja else en
        def prop(layout,k):
            if ja and k in ('brush','surface','normal','smooth','extend','depth','recon_depth'):
                row=layout.row(); row.label(text=labels[k])
                row.menu('MRS_MT_'+k,text=choices.get(getattr(s,k),getattr(s,k)))
            elif ja: layout.prop(s,k,text=labels.get(k,k))
            else: layout.prop(s,k)
        def section(key,en,jp):
            box=l.box()
            row=box.row()
            opened=getattr(s,'show_'+key)
            row.prop(s,'show_'+key,text=tr(en,jp),icon='TRIA_DOWN' if opened else 'TRIA_RIGHT',emboss=False)
            return box.column() if opened else None
        box=section('brush','Reference Brush','参照ブラシ')
        if box is not None:
            prop(box,'reference')
            for pair in [('Smooth','Push'),('Extend','Offset')]:
                row=box.row(align=True)
                for kind in pair:
                    op=row.operator('mrs.select_tool',text=choices[kind] if ja else kind,depress=s.brush==kind)
                    op.kind=kind
            row=box.row()
            row.prop(s,'show_brush_settings',text=tr('Brush settings','ブラシの設定'),icon='TRIA_DOWN' if s.show_brush_settings else 'TRIA_RIGHT',emboss=False)
            if s.show_brush_settings:
                for k in ['radius','strength','reach','follow','preview']: prop(box,k)
                if s.brush!='Offset' or s.normal=='Surface': prop(box,'surface')
                if s.brush=='Offset': prop(box,'normal')
                if s.brush=='Smooth': prop(box,'smooth')
                if s.brush=='Extend':
                    prop(box,'extend'); prop(box,'depth')
                    if s.depth=='Fixed': prop(box,'fixed')
                if (s.surface=='Poisson' and (s.brush!='Offset' or s.normal=='Surface')) or (s.brush=='Extend' and s.extend=='ARAP'):
                    box.label(text=tr('Selected method is not implemented','選択した方法は未実装です'),icon='INFO')
            box.label(text=tr('Sculpt Mode: drag; release to commit','スカルプトモードでドラッグ・離して確定'))
            box.operator('mrs.export',text=tr('Export settings JSON','設定をJSON出力'))
        box=section('bridge','Mesh Bridge','メッシュブリッジ')
        if box is not None:
            box.prop(s,'bridge_spacing',text=tr('Mesh spacing','メッシュ間隔'))
            box.operator('mrs.bridge',text=tr('Start picking points','点の選択を開始'))
            box.label(text=tr('3+ points in boundary order; Enter','外周順に3点以上・Enterで面を作成'))
        box=section('recon','Surface Reconstruction','表面再構築')
        if box is not None:
            prop(box,'reference')
            for k in ['recon_cell','recon_depth','recon_flip','recon_holes','recon_smooth']: prop(box,k)
            box.label(text=tr('Replaces masked faces; boundary is not welded','マスク面を置換（境界は未接合）'))
            box.operator('mrs.reconstruct',text=tr('Replace masked surface','マスク範囲を表面再構築'))
        box=section('projection','Mask painting and extraction','マスク描画範囲・領域抽出')
        if box is not None:
            box.prop(s,'projection_source',text=tr('Base mesh','ベースメッシュ'))
            box.prop(s,'projection_target',text=tr('Working mesh','作業メッシュ'))
            box.operator('mrs.select_reference',text=tr('Select reference','① 参照メッシュを全選択'))
            box.prop(s,'overlap_distance',text=tr('Overlap tolerance','投影許容距離'))
            box.operator('mrs.overlap_mask',text=tr('Project mask','② 選択範囲を投影・マスク'))
            box.operator('mrs.native_mask_adjust',text=tr('Invert mask','③ マスク反転')).action='INVERT'
            box.operator('mrs.projection_boundary',text=tr('Detect boundaries','④ 非多様体境界を取得'))
            box.prop(s,'hole_match',text=tr('Boundary match distance','境界対応距離'))
            box.prop(s,'hole_limit_margin',text=tr('Limit margin','横幅制限'))
            if s.hole_limit_margin: box.prop(s,'hole_margin',text=tr('Margin','横幅・輪郭余白'))
            box.prop(s,'hole_limit_depth',text=tr('Limit depth','奥行き制限'))
            if s.hole_limit_depth: box.prop(s,'hole_depth',text=tr('Depth','奥行き'))
            box.operator('mrs.hole_limit',text=tr('Limit to holes','⑤ 境界基準でマスクを限定'))
            box.prop(s,'purge_upper',text=tr('Above surface','表面上方向'))
            box.prop(s,'purge_lower',text=tr('Below surface','表面下方向'))
            box.prop(s,'purge_boundary',text=tr('Protect boundary width','境界保護幅'))
            box.operator('mrs.purge_overlap',text=tr('Exclude mask over existing surface','既存表面上のマスクを除外'))
            box.prop(s,'base_mask_steps',text=tr('Mask adjustment steps','拡大・縮小の段数'))
            row=box.row(align=True)
            row.operator('mrs.native_mask_adjust',text=tr('Grow mask','② 保護範囲拡大')).action='GROW'
            row.operator('mrs.native_mask_adjust',text=tr('Shrink mask','縮小')).action='SHRINK'
            box.operator('mrs.native_mask_adjust',text=tr('Invert mask','マスク反転')).action='INVERT'
            box.label(text=tr('Use standard Sculpt Mask brush','標準マスクブラシで手動調整'))
            box.operator('mrs.clear_mask',text=tr('Clear mask','マスク全解除')).use_target=True
            box.prop(s,'extract_overlap_steps',text=tr('Mask outline width','マスク輪郭幅（両側・段数）'))
            box.operator('mrs.outline_mask',text=tr('Calculate outline band','マスク輪郭帯を生成'))
            row=box.row(align=True)
            row.operator('mrs.review_mask',text=tr('Review masked','⑥ マスク側のみ表示')).action='MASKED'
            row.operator('mrs.review_mask',text=tr('Review unmasked','非マスク側確認')).action='UNMASKED'
            box.operator('mrs.review_mask',text=tr('Show all','全表示')).action='SHOW'
            box.operator('mrs.extract_mask',text=tr('Extract masked surface','⑦ マスク部分を抽出')).masked=True
            box.operator('mrs.extract_mask',text=tr('Extract unmasked surface','非マスク部分を抽出')).masked=False
        box=section('orientation','Face orientation','面の表裏をそろえる')
        if box is not None:
            box.label(text=tr('Mask the area, then click the front side','マスク範囲を指定し、表にしたい側をクリック'))
            box.operator('mrs.orient_mask',text=tr('Choose front side','表にする側を指定'))


class MRS_OT_enum_choice(bpy.types.Operator):
    bl_idname='mrs.enum_choice'
    bl_label='Select option / 選択'
    bl_options={'REGISTER','UNDO'}
    key: StringProperty()
    value: StringProperty()
    def execute(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        if self.key not in ('brush','surface','normal','smooth','extend','depth','recon_depth'): return {'CANCELLED'}
        setattr(c.scene.mrs,self.key,self.value)
        return {'FINISHED'}

def make_choice_menu(key):
    def draw(self,c):
        labels={"Smooth":"平滑化","Push":"凹凸補正","Extend":"境界延長","Offset":"法線移動","Plane":"平面","Quadratic":"二次曲面","RBF":"RBF曲面","Poisson":"ポアソン（未実装）","Nearest":"最も近い点","Weighted":"重み付き平均","PCA":"主成分分析","Surface":"推定曲面","Laplacian":"ラプラシアン","Taubin":"Taubin","Bilateral":"バイラテラル","Offset-preserving":"距離を保つ","Distance":"距離による重み付け","ARAP":"ARAP（未実装）","Edge constraints":"辺の長さを保つ","Per vertex":"頂点ごと","Local mean":"周辺の平均","Boundary interpolation":"境界から補間","Fixed":"固定","Median":"中央値","Mean":"平均","Outer":"最外面","Inner":"最内面"}
        for item in c.scene.mrs.bl_rna.properties[key].enum_items:
            op=self.layout.operator('mrs.enum_choice',text=labels.get(item.identifier,item.name))
            op.key=key; op.value=item.identifier
    return type('MRS_MT_'+key,(bpy.types.Menu,),{'__module__':__name__,'bl_idname':'MRS_MT_'+key,'bl_label':'選択','draw':draw})
choice_menus=tuple(make_choice_menu(k) for k in ('brush','surface','normal','smooth','extend','depth','recon_depth'))
class MRS_OT_select_tool(bpy.types.Operator):
    bl_idname='mrs.select_tool'
    bl_label='Select reference sculpt tool'
    bl_options={'REGISTER','UNDO'}
    kind: StringProperty()
    def execute(self,c):
        if not c.preferences.edit.use_global_undo:
            self.report({'ERROR'},'Preferences > System > Global Undo を有効にしてください'); return {'CANCELLED'}
        if not c.object or c.object.mode!='SCULPT':
            self.report({'ERROR'},'スカルプトモードに切り替えてください'); return {'CANCELLED'}
        result=bpy.ops.wm.tool_set_by_id(name='mrs.'+self.kind.lower())
        if 'FINISHED' in result: c.scene.mrs.brush=self.kind
        return result

def make_sculpt_tool(kind):
    return type('MRS_WST_'+kind,(bpy.types.WorkSpaceTool,),{
        '__module__':__name__, 'bl_space_type':'VIEW_3D','bl_context_mode':'SCULPT',
        'bl_idname':'mrs.'+kind.lower(),'bl_label':'Reference '+kind,
        'bl_description':'Reference mesh '+kind+'; drag to deform',
        'bl_icon':'ops.generic.select_circle',
        'bl_keymap':(('mrs.brush',{'type':'LEFTMOUSE','value':'PRESS'},{'properties':[('kind',kind)]}),
                     ('mrs.brush',{'type':'LEFTMOUSE','value':'PRESS','ctrl':True},{'properties':[('kind',kind)]})),
    })
sculpt_tools=tuple(make_sculpt_tool(k) for k in ('Smooth','Push','Extend','Offset'))
classes=(MRSSettings,MRS_OT_add_seed,MRS_OT_rim,MRS_OT_clear_rim,MRS_OT_classify,MRS_OT_select_tool,MRS_OT_enum_choice,MRS_OT_brush,MRS_OT_reconstruct,MRS_OT_projection_boundary,MRS_OT_projection_clear,MRS_OT_clip,MRS_OT_base_mask,MRS_OT_mask_brush,MRS_OT_mask_history,MRS_OT_mask_tool,MRS_OT_boundary_curve,MRS_OT_clear_mask,MRS_OT_overlap_mask,MRS_OT_select_reference,MRS_OT_hole_limit,MRS_OT_purge_overlap,MRS_OT_native_mask_adjust,MRS_OT_outline_mask,MRS_OT_review_mask,MRS_OT_extract_mask,MRS_OT_orient_mask,MRS_OT_debris,MRS_OT_bridge,MRS_OT_export,MRS_PT_panel)+choice_menus
def register():
    global _mask_draw
    _mask_draw=None
    for cls in classes:bpy.utils.register_class(cls)
    bpy.types.Scene.mrs=PointerProperty(type=MRSSettings)
    for tool in sculpt_tools: bpy.utils.register_tool(tool,separator=True)
def unregister():
    global _mask_draw
    if _mask_draw: bpy.types.SpaceView3D.draw_handler_remove(_mask_draw,'WINDOW'); _mask_draw=None
    _mask_sessions.clear()
    for tool in reversed(sculpt_tools): bpy.utils.unregister_tool(tool)
    clear_projection_preview()
    del bpy.types.Scene.mrs
    for cls in reversed(classes):bpy.utils.unregister_class(cls)