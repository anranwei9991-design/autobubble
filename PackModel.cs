using System;
using System.Runtime.InteropServices;
using System.Linq;
using System.Globalization;
using SolidWorks.Interop.sldworks;

internal static class PackModel
{
    private static Body2 Combine(Body2 a, Body2 b, int op)
    {
        int error;
        var result = (object[])a.Operations2(op,b,out error);
        if (error!=0 || result==null || result.Length!=1) throw new InvalidOperationException("Rail solid operation "+error);
        return (Body2)result[0];
    }
    private static Body2 Clip(ISldWorks sw,Body2 body,double low,double height)
    {
        var tool=(ModelDoc2)sw.NewDocument(sw.GetUserPreferenceStringValue(8),0,0,0);
        Body2 box;
        try {
            var plane=(Feature)tool.FirstFeature();
            while(plane!=null && plane.GetTypeName2()!="RefPlane") plane=(Feature)plane.GetNextFeature();
            if(plane==null || !plane.Select2(false,0)) throw new InvalidOperationException("Tool plane not found");
            tool.SketchManager.InsertSketch(true);
            tool.SketchManager.CreateCornerRectangle(-.05,-.05,0,.05,.05,0);
            tool.SketchManager.InsertSketch(true);
            var extrusion=tool.FeatureManager.FeatureExtrusion2(true,false,false,0,0,height,0,false,false,false,false,0,0,false,false,false,false,true,true,true,0,0,false);
            if(extrusion==null) throw new InvalidOperationException("Clipping extrusion failed.");
            box=(Body2)((Body2)((object[])((PartDoc)tool).GetBodies2(0,false))[0]).Copy();
            MoveBody((MathUtility)sw.GetMathUtility(),box,0,low);
        } finally {sw.CloseDoc(tool.GetTitle());}
        return Combine(body,box,15901);
    }
    private static void MoveBody(MathUtility util,Body2 body,double y,double z)
    {
        var t=(MathTransform)util.CreateTransform(new double[]{1,0,0,0,1,0,0,0,1,0,y,z,1,0,0,0});
        if (!body.ApplyTransform(t)) throw new InvalidOperationException("Rail transform failed.");
    }
    private static void Rail(ISldWorks sw,string[] args)
    {
        var source=(PartDoc)sw.GetOpenDocumentByName(args[1]);int index=int.Parse(args[3]);
        var original=(Body2)((object[])source.GetBodies2(0,false))[index];
        var modeler=(Modeler)sw.GetModeler();var math=(MathUtility)sw.GetMathUtility();
        double first=double.Parse(args[4],CultureInfo.InvariantCulture);
        double baseY=double.Parse(args[5],CultureInfo.InvariantCulture);
        int count=int.Parse(args[6]);double length=(count-1)*.060+.040;
        Body2 body;
        if (args[7]=="single") body=Clip(sw,(Body2)original.Copy(),first-.020,length);
        else {
            var cell=Clip(sw,(Body2)original.Copy(),first-.030,.060);
            body=(Body2)cell.Copy();
            for(int i=1;i<count;i++){var next=(Body2)cell.Copy();MoveBody(math,next,0,i*.060);body=Combine(body,next,15903);}
            body=Clip(sw,body,first-.020,length);
        }
        MoveBody(math,body,-baseY,-first-(count-1)*.030);
        var doc=(ModelDoc2)sw.NewDocument(sw.GetUserPreferenceStringValue(8),0,0,0);
        try{
            var feature=((PartDoc)doc).CreateFeatureFromBody3(body,false,0);
            if(feature==null)throw new InvalidOperationException("Rail feature failed.");
            int err=0,warn=0;
            if(!doc.Extension.SaveAs(args[2],0,1,null,ref err,ref warn) || err!=0)
                throw new InvalidOperationException("Rail save failed "+err);
        } finally{sw.CloseDoc(doc.GetTitle());}
    }
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            var sw = (ISldWorks)Marshal.GetActiveObject("SldWorks.Application");
            if(args[0]=="rail"){Rail(sw,args);return 0;}
            var model = (IModelDoc2)sw.GetOpenDocumentByName(args[0]);
            if (model == null) throw new InvalidOperationException("Source document is not loaded.");
            var extension = model.Extension;
            var pack = extension.GetPackAndGo();
            pack.IncludeDrawings = false;
            pack.IncludeToolboxComponents = true;
            pack.FlattenToSingleFolder = true;
            pack.AddPrefix = args[2];
            if (!pack.SetSaveToName(true, args[1])) throw new InvalidOperationException("Invalid destination.");
            var statuses = (int[])extension.SavePackAndGo(pack);
            if (statuses == null || statuses.Length == 0 || Array.Exists(statuses, value => value != 0))
                throw new InvalidOperationException("Pack and Go returned an incomplete package.");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.ToString());
            return 1;
        }
    }
}
