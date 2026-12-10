import { NextRequest, NextResponse } from "next/server";
import { locales, categories } from "../../../lib/i18n";
export async function GET(request:NextRequest){
 const query=request.nextUrl.searchParams;
 const locale=query.get("locale")??"en";
 const category=query.get("category");
 if(!Object.hasOwn(locales,locale)||(category&&!categories.some(c=>c===category)))return NextResponse.json({detail:"Invalid query"},{status:400});
 const base=process.env.KIDS_API_BASE_URL;
 if(!base)return NextResponse.json({detail:"Catalogue unavailable"},{status:503});
 try{
  const url=new URL("/v1/episodes",base);
  url.searchParams.set("locale",locale);
  if(category)url.searchParams.set("category",category);
  const upstream=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(5000),redirect:"error"});
  if(!upstream.ok)throw new Error("Upstream error");
  return NextResponse.json(await upstream.json(),{headers:{"Cache-Control":"no-store"}});
 }catch{return NextResponse.json({detail:"Catalogue unavailable"},{status:503});}
}
