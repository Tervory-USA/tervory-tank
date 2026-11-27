"use client";

import { Sha256 } from "@aws-crypto/sha256-js";

const base = "/api/assistant-import/imports";
const blockSize = 1024 * 1024;
const hex = (bytes:Uint8Array) => Array.from(bytes,b=>b.toString(16).padStart(2,"0")).join("");
const base64 = (bytes:Uint8Array) => {
  let text = "";
  for (let pos=0;pos<bytes.length;pos+=8192) text += String.fromCharCode(...bytes.subarray(pos,pos+8192));
  return btoa(text);
};

async function request(path:string, method:string, data?:unknown, signal?:AbortSignal) {
  const result = await fetch(base + path,{method,signal,cache:"no-store",headers:{"Content-Type":"application/json"},
    body:data===undefined ? undefined : JSON.stringify(data)});
  if (!result.ok) throw new Error(String(result.status));
  return result.json();
}

export async function upload(file:File, source:string, signal?:AbortSignal) {
  const digest = new Sha256();
  for (let offset=0;offset<file.size;offset+=blockSize) {
    signal?.throwIfAborted();
    digest.update(new Uint8Array(await file.slice(offset,offset+blockSize).arrayBuffer()));
  }
  const job = await request("/upload","POST",{bytes:file.size,source,sha256:hex(await digest.digest())},signal);
  let offset = job.received;
  while (offset<file.size) {
    const bytes = new Uint8Array(await file.slice(offset,offset+blockSize).arrayBuffer());
    const hash = hex(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)));
    const part = await request(`/${job.id}/upload`,"POST",{position:offset,sha256:hash,data:base64(bytes)},signal);
    if (!Number.isSafeInteger(part.received) || part.received < offset+bytes.length || part.received>file.size) throw new Error("409");
    offset=part.received;
  }
  return job.id as string;
}
export const preview = (id:string, signal?:AbortSignal) => request(`/${id}/preview`,"GET",undefined,signal);
export const confirm = (id:string, selection:Record<string,string[]|null>, signal?:AbortSignal) =>
  request(`/${id}/confirm`,"POST",{selection},signal);
export const status = (id?:string, signal?:AbortSignal) => request(id?`/${id}/status`:"/status","GET",undefined,signal);
export const remove = (id:string, signal?:AbortSignal) => request(`/${id}`,"DELETE",undefined,signal);

export const choices = (id:string,category:string,offset=0,signal?:AbortSignal) =>
  request(`/${id}/preview?${new URLSearchParams({category,offset:String(offset)})}`,"GET",undefined,signal);
