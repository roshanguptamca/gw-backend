"use client";
import {useEffect,useState} from "react";
import { locales, messages, categories, type Locale } from "../lib/i18n";
type Episode = {id:string;slug:string;title:string;locale:Locale;duration_seconds:number;category:string};
export default function Catalogue() {
  const [ui,setUi]=useState<Locale>("en");
  const [audio,setAudio]=useState<Locale>("hi");
  const [category,setCategory]=useState("");
  const [rows,setRows]=useState<Episode[]>([]);
  const [state,setState]=useState<"loading"|"ready"|"error">("loading");
  const [retry,setRetry]=useState(0);
  const t=messages[ui];
  useEffect(()=>{document.documentElement.lang=ui;},[ui]);
  useEffect(()=>{
    const controller=new AbortController();
    setState("loading");setRows([]);
    const query=new URLSearchParams({locale:audio});
    if(category)query.set("category",category);
    fetch("/api/episodes?"+query,{signal:controller.signal,cache:"no-store"})
      .then(async r=>{if(!r.ok)throw new Error("Catalogue unavailable");return await r.json();})
      .then(data=>{if(!controller.signal.aborted){if(!Array.isArray(data))throw new Error("Invalid catalogue");setRows(data);setState("ready");}})
      .catch(()=>{if(!controller.signal.aborted)setState("error");});
    return ()=>controller.abort();
  },[audio,category,retry]);
  return <><header><a href="https://guidewisey.com">GuideWisey</a><h1>GuideWisey Kids</h1><label>{t.ui}<select value={ui} onChange={e=>setUi(e.target.value as Locale)}>{Object.entries(locales).map(([v,n])=><option key={v} value={v}>{n}</option>)}</select></label></header>
  <main><section className="hero"><h2>{t.hero}</h2><p>{t.free}</p></section><div className="filters"><label>{t.content}<select value={audio} onChange={e=>setAudio(e.target.value as Locale)}>{Object.entries(locales).map(([v,n])=><option key={v} value={v}>{n}</option>)}</select></label><label>{t.category}<select value={category} onChange={e=>setCategory(e.target.value)}><option value="">{t.all}</option>{categories.map((c,i)=><option key={c} value={c}>{t.categories[i]}</option>)}</select></label></div>
  <div role="status" aria-live="polite">{state==="loading"?t.loading:state==="error"?t.error:rows.length===0?t.empty:""}</div>{state==="error"&&<button onClick={()=>setRetry(x=>x+1)}>{t.retry}</button>}
  <section className="grid">{rows.map(row=><article key={row.id}><h3 lang={row.locale}>{row.title}</h3>{row.locale!==audio&&<p>{t.fallback}: {locales[row.locale]??row.locale}</p>}<p>{Math.ceil(row.duration_seconds/60)} {t.minutes}</p></article>)}</section></main></>;
}
