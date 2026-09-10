import { req } from './client';
export interface ConversationContext { channel: 'platform'|'merchant'; product_id?:string;product_name?:string;order_id?:string;order_no?:string;shop_name?:string;shop_slug?:string }
export interface Conversation {id:string;subject:string;status:string;order_no:string;context:ConversationContext;updated_at:string;unread_count?:number;preview?:string}
export interface Message {id:string;author_kind:'customer'|'agent';author_name:string;body:string;created_at:string}
export interface MessagePage {messages:Message[];has_more:boolean}
export interface Start {channel:'platform'|'merchant';product_id?:string;order_id?:string}
const base='/v1/support/buyer/tickets';
export const buyerSupport={
 destination:(target:Start)=>req<{ticket:Conversation|null}>('/v1/support/buyer/destination',{auth:true,query:target}),
 list:(offset=0)=>req<{tickets:Conversation[];total:number;unread_count:number}>(base,{auth:true,query:{offset}}),
 detail:(id:string)=>req<Conversation>(`${base}/${encodeURIComponent(id)}`,{auth:true}),
 messages:(id:string,cursor:{before?:string;after?:string}={})=>req<MessagePage>(`${base}/${encodeURIComponent(id)}/messages`,{auth:true,query:cursor}),
 start:(target:Start,body:string,key:string)=>req<Conversation>(base,{auth:true,method:'POST',body:{...target,body,client_message_id:key,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone}}),
 send:(id:string,body:string,key:string)=>req<Message>(`${base}/${encodeURIComponent(id)}/messages`,{auth:true,method:'POST',body:{body,client_message_id:key}}),
 read:(id:string,message_id:string)=>req(`${base}/${encodeURIComponent(id)}/read`,{auth:true,method:'POST',body:{message_id}}),
};
export function supportLink(target:Start|'history'='history') {const q=new URLSearchParams({support:typeof target==='string'?target:target.channel});if(typeof target!=='string'){if(target.product_id)q.set('supportProduct',target.product_id);if(target.order_id)q.set('supportOrder',target.order_id);}return '/messages?'+q;}
