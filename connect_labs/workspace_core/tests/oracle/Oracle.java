import java.io.*; import java.nio.file.*; import java.util.*;
import org.json.*;
import org.javarosa.core.model.*; import org.javarosa.core.model.condition.*; import org.javarosa.core.model.data.*;
import org.javarosa.core.model.data.helper.Selection; import org.javarosa.core.model.instance.*;
import org.javarosa.form.api.*; import org.javarosa.model.xform.XFormSerializingVisitor; import org.javarosa.xform.parse.XFormParser;
import org.javarosa.xpath.*; import org.javarosa.xpath.expr.*; import org.javarosa.xpath.parser.*;
import org.javarosa.xml.*; import org.kxml2.io.KXmlParser;
import org.javarosa.model.xform.XPathReference;

public class Oracle {
  static String norm(String p){ String[] parts=p.split("/"); StringBuilder sb=new StringBuilder(); int i=0;
    for(String s:parts){ if(s.isEmpty()) continue; sb.append("/").append(s); if(i>0&&!s.contains("[")&&!s.startsWith("@")) sb.append("[1]"); i++; } return sb.toString(); }
  static String show(Object o){ return o.getClass().getSimpleName(); }
  static FormIndex find(FormEntryController c, FormEntryModel m, String path, int ev){
    c.jumpToIndex(FormIndex.createBeginningOfFormIndex()); int n=0;
    while(true){ int e=c.stepToNextEvent(); if(e==FormEntryController.EVENT_END_OF_FORM||n++>20000) return null;
      FormIndex ix=m.getFormIndex(); String r=ix.getReference()==null?"":norm(ix.getReference().toString(true));
      if(e!=ev) continue;
      if(ev==FormEntryController.EVENT_PROMPT_NEW_REPEAT){ String g=r.replaceAll("\\[\\d+\\]$",""); if(g.equals(norm(path).replaceAll("\\[\\d+\\]$",""))) return ix; }
      else if(r.equals(norm(path))) return ix; } }
  static List<String> walk(FormEntryController c, FormEntryModel m){ List<String> out=new ArrayList<>(); c.jumpToIndex(FormIndex.createBeginningOfFormIndex());
    while(true){ int e=c.stepToNextEvent(); if(e==FormEntryController.EVENT_END_OF_FORM||out.size()>5000) return out;
      if(e==FormEntryController.EVENT_QUESTION){ FormEntryPrompt p=m.getQuestionPrompt(); String s="Q "+norm(m.getFormIndex().getReference().toString(true))+(p.isRequired()?" req":"")+(p.isReadOnly()?" ro":"");
          if(p.getQuestion().getControlType()==Constants.CONTROL_SELECT_ONE||p.getQuestion().getControlType()==Constants.CONTROL_SELECT_MULTI){ s+=" {"; for(SelectChoice ch:p.getSelectChoices()) s+=ch.getValue()+"="+p.getSelectChoiceText(ch)+"|"; s+="}"; } out.add(s); }
      else if(e==FormEntryController.EVENT_PROMPT_NEW_REPEAT) out.add("+ "+norm(m.getFormIndex().getReference().toString(true)));
      else if(e==FormEntryController.EVENT_REPEAT) out.add("R "+norm(m.getFormIndex().getReference().toString(true))); } }
  static JSONObject run(JSONObject k){ JSONObject out=new JSONObject(); JSONArray log=new JSONArray(); out.put("log",log); String at="parse";
    try{
      FormDef f=new XFormParser(new StringReader(k.getString("form"))).parse();
      final JSONObject ins=k.optJSONObject("instances")==null?new JSONObject():k.getJSONObject("instances");
      InstanceInitializationFactory iif=new InstanceInitializationFactory(){ public InstanceRoot generateRoot(ExternalDataInstance i){ try{
          String x=ins.optString(i.getInstanceId(),null); if(x==null) return ConcreteInstanceRoot.NULL;
          KXmlParser p=ElementParser.instantiateParser(new ByteArrayInputStream(x.getBytes("UTF-8"))); TreeElement te=new TreeElementParser(p,0,i.getInstanceId()).parse(); te.setParent(i.getBase()); return new ConcreteInstanceRoot(te);
        }catch(Exception e){ throw new RuntimeException(e);} } };
      // what a form's web address answers here: the parameters it was sent, a number, or nothing
      f.setSendCalloutHandler((url,given)->{ if(url.endsWith("/none")) throw new RuntimeException("no answer"); if(url.endsWith("/seven")) return "7";
          TreeSet<String> all=new TreeSet<>(); if(given!=null) for(Map.Entry<String,String> e:given.entries()) all.add(e.getKey()+"="+e.getValue()); return "["+String.join("&",all)+"]"; });
      at="open"; f.getEvaluationContext().addFunctionHandler(new IFunctionHandler(){ public String getName(){return "here";} public Vector getPrototypes(){ Vector v=new Vector(); v.add(new Class[0]); return v;} public boolean rawArgs(){return false;} public Object eval(Object[] a,EvaluationContext e){ return "1.5 2.5 3.0 4.0"; } }); f.initialize(true,iif,k.optString("locale",null),false);
      FormEntryModel m=new FormEntryModel(f); FormEntryController c=new FormEntryController(m);
      JSONArray ops=k.optJSONArray("ops"); at="ops";
      for(int i=0;ops!=null&&i<ops.length();i++){ JSONObject o=ops.getJSONObject(i); String path=o.getString("path"); String r;
        try{ if(o.getString("op").equals("add")){ FormIndex ix=find(c,m,path,FormEntryController.EVENT_PROMPT_NEW_REPEAT); if(ix==null) r="nowhere"; else { c.jumpToIndex(ix); c.newRepeat(ix); r="ok"; } }
          else if(o.getString("op").equals("delete")){ FormIndex ix=find(c,m,path,FormEntryController.EVENT_REPEAT); if(ix==null) r="nowhere"; else { c.deleteRepeat(ix); r="ok"; } }
          else { FormIndex ix=find(c,m,path,FormEntryController.EVENT_QUESTION); if(ix==null) r="not-asked"; else { FormEntryPrompt p=m.getQuestionPrompt(ix); Object v=o.opt("value"); IAnswerData d=null;
              int ct=p.getQuestion().getControlType(); String s=v==null||v==JSONObject.NULL?"":v.toString();
              if(!s.isEmpty()){ if(ct==Constants.CONTROL_SELECT_ONE||ct==Constants.CONTROL_SELECT_MULTI){ Vector<Selection> sel=new Vector<>(); for(String one: ct==Constants.CONTROL_SELECT_ONE?new String[]{s}:s.split(" ")){ boolean ok=false; for(SelectChoice ch:p.getSelectChoices()) if(ch.getValue().equals(one)){ sel.add(ch.selection()); ok=true; break; } if(!ok) throw new RuntimeException("no choice "+one); }
                    d= ct==Constants.CONTROL_SELECT_ONE?new SelectOneData(sel.get(0)):new SelectMultiData(sel); }
                else d=AnswerDataFactory.template(ct,p.getDataType()).cast(new UncastData(s)); }
              int res=c.answerQuestion(ix,d); r= res==0?"ok":res==1?"required":res==2?"constraint":"r"+res; } } }
        catch(Exception e){ r="error: "+e.getClass().getSimpleName()+": "+e.getMessage(); } log.put(r); }
      at="exprs"; JSONArray ex=k.optJSONArray("exprs"); JSONArray er=new JSONArray(); out.put("exprs",er);
      for(int i=0;ex!=null&&i<ex.length();i++){ JSONArray e=ex.getJSONArray(i); try{ TreeReference ref=XPathReference.getPathExpr(e.getString(0)).getReference();
          EvaluationContext base=f.getEvaluationContext(); TreeReference cr=ref; Vector<TreeReference> xs=base.expandReference(ref); if(xs!=null&&xs.size()>0) cr=xs.get(0);
          Object v=FunctionUtils.unpack(XPathParseTool.parseXPath(e.getString(1)).eval(f.getMainInstance(),new EvaluationContext(base,cr)));
          if(v instanceof Object[]){ StringBuilder sb=new StringBuilder(); for(Object x:(Object[])v) sb.append(x).append("|"); er.put(new JSONArray().put("Seq").put(sb.toString())); }
          else if(v instanceof Date) er.put(new JSONArray().put("Date").put(org.javarosa.core.model.utils.DateUtils.formatDateTime((Date)v,1)));
          else if(v.getClass().getSimpleName().equals("JsonValue")) er.put(new JSONArray().put("Json").put(v.getClass().getMethod("getJson").invoke(v)));
          else er.put(new JSONArray().put(show(v)).put(v instanceof Double?Double.toString((Double)v):v.toString()));
        }catch(Throwable t){ er.put(new JSONArray().put("Error").put(t.getClass().getSimpleName()+": "+t.getMessage())); } }
      at="walk"; if(k.optBoolean("walk",true)) out.put("walk",new JSONArray(walk(c,m)));
      at="finish"; if(k.optBoolean("finish",true)) f.postProcessInstance();
      out.put("xml",new String(new XFormSerializingVisitor().serializeInstance(f.getInstance()),"UTF-8"));
    }catch(Throwable t){ out.put("error",at+": "+t.getClass().getSimpleName()+": "+t.getMessage()); }
    return out; }
  public static void main(String[] a) throws Exception{ PrintStream real=System.out; org.javarosa.xform.util.CalendarUtils.setArrayDataSource(new org.commcare.util.DefaultArrayDataSource()); System.setOut(new PrintStream(OutputStream.nullOutputStream()));
    JSONArray in=new JSONArray(new String(Files.readAllBytes(Paths.get(a[0])),"UTF-8")); JSONArray out=new JSONArray(); for(int i=0;i<in.length();i++) out.put(run(in.getJSONObject(i)));
    Files.write(Paths.get(a[1]),out.toString(1).getBytes("UTF-8")); System.exit(0); }
}
