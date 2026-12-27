from itertools import product
from pathlib import Path
import subprocess
import tempfile
import numpy as np


def hole_runs(points,pitch,tolerance):
    """Maximal straight, uninterrupted hole rows. Coordinates use the caller's units."""
    pts=[np.asarray(p,dtype=float) for p in points]
    index={}
    for i,p in enumerate(pts):index.setdefault(tuple(np.floor(p/pitch).astype(int)),[]).append(i)
    offsets=list(product((-1,0,1),repeat=len(pts[0]))) if pts else []
    def neighbors(p):
        cell=np.floor(p/pitch).astype(int)
        return [j for off in offsets for j in index.get(tuple(cell+off),())]
    def at(p):
        return next((j for j in neighbors(p) if np.linalg.norm(pts[j]-p)<tolerance),None)
    seen=set()
    for i,p in enumerate(pts):
        for j in neighbors(p):
            diff=pts[j]-p
            if abs(np.linalg.norm(diff)-pitch)>tolerance:continue
            axis=diff/np.linalg.norm(diff)
            first=next((v for v in axis if abs(v)>1e-5),0)
            if first<0 or at(p-pitch*axis) is not None:continue
            series=[i,j]
            while True:
                n=at(p+len(series)*pitch*axis)
                if n is None or n in series:break
                series.append(n)
            key=tuple(sorted(series))
            if len(series)>=3 and key not in seen:
                seen.add(key)
                yield (p+pts[series[-1]])/2,axis,len(series)


def rail_path(root,series,count):
    length=60*(count-1)+40
    return Path(root)/series/"定长"/f"{series}-L{length}-{count}孔.SLDPRT"


def make_rail(sw,template,series,count,root):
    from engine import ASSETS,TOL,val,ref,planar_holes
    file=rail_path(root,series,count)
    if file.is_file():return str(file)
    file.parent.mkdir(parents=True,exist_ok=True)
    orig=val(sw.ActiveDoc.GetTitle);new=None
    part=sw.GetOpenDocumentByName(template)
    owned=not part
    try:
        if owned:part=sw.OpenDoc6(template,1,1,series+"CA",ref(),ref())
        if not part:raise RuntimeError("找不到导轨母件："+template)
        bodies=part.GetBodies2(0,False)
        base_y=-.0043 if series=="HGH20" else -.0056
        through=.006 if series=="HGH20" else .007
        source=None;holes=[]
        for index,body in enumerate(bodies or ()):
            for face in val(body.GetFaces):
                surf=val(face.GetSurface)
                if not val(surf.IsPlane):continue
                pr=np.array(val(surf.PlaneParams))
                if abs(pr[1])<.99999 or abs(pr[4]-base_y)>TOL:continue
                h=[p[2] for p,d in planar_holes(face) if abs(d-through)<TOL and abs(p[0])<TOL]
                if len(h)>len(holes):source=body;body_index=index;holes=sorted(h)
        if len(holes)<3:raise RuntimeError("导轨母件没有匹配的安装孔。")
        pitch=.060;end=.020;length=pitch*(count-1)+2*end
        if count<=len(holes) and holes[0]-end>=val(source.GetBodyBox)[2]-1e-8 and holes[count-1]+end<=val(source.GetBodyBox)[5]+1e-8:
            first=holes[0];mode='single'
        else:
            first=holes[len(holes)//2];mode='repeat'
        tmp=tempfile.TemporaryDirectory(prefix="cy_rail_")
        check=Path(tmp.name)/file.name
        result=subprocess.run([str(ASSETS/"PackModel.exe"),"rail",template,str(check),str(body_index),str(first),str(base_y),str(count),mode],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=180)
        if result.returncode:raise RuntimeError(result.stderr.decode("mbcs","replace"))
        new=sw.OpenDoc6(str(check),1,1,"",ref(),ref())
        if not new:raise RuntimeError("定长导轨回读失败。")
        actual=new.GetBodies2(0,False)[0]
        bb=np.array(val(actual.GetBodyBox))
        if abs(bb[5]-bb[2]-length)>TOL:raise RuntimeError("导轨长度核对失败。")
        positions=[]
        for f in val(actual.GetFaces):
            s=val(f.GetSurface)
            if val(s.IsPlane) and abs(val(s.PlaneParams)[1])>.999 and abs(val(s.PlaneParams)[4])<TOL:
                positions.extend(p[2] for p,d in planar_holes(f) if abs(d-through)<TOL)
        expected=np.arange(count)*pitch-(count-1)*pitch/2
        if len(positions)!=count or max(abs(np.sort(positions)-expected))>TOL:raise RuntimeError("导轨孔数或首末孔位核对失败。")
        sw.CloseDoc(val(new.GetTitle));new=None
        import shutil
        staging=file.with_suffix(".tmp")
        shutil.copyfile(check,staging);staging.replace(file)
        tmp.cleanup()
        return str(file)
    finally:
        if new:sw.CloseDoc(val(new.GetTitle))
        if owned and part:sw.CloseDoc(val(part.GetTitle))
        sw.ActivateDoc3(orig,False,2,ref())
