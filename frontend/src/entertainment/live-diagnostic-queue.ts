export type ClientDiagnostic = {
 stage: string; event: string; status?: string; reason_code?: string; capture_epoch?: number;
 elapsed_ms?: number; video_ready_state?: number; video_network_state?: number;
};
type Queued = ClientDiagnostic & {client_seq: number; client_stream_id: string; client_at: string};
type Body = {events: Queued[]; omitted_count: number};
type Sender = (attempt: string, body: Body, signal: AbortSignal) => Promise<unknown>;

/** Per-owner/epoch in-memory queue. Never retries a start or stores request credentials. */
export class LiveDiagnosticQueue {
 private queue: Queued[] = [];
 private serverAttempt?: string;
 private sequence = 0;
 private readonly streamId = crypto.randomUUID();
 private dropped = 0;
 private flightCount = 0;
 private disposed = false;
 private timer?: ReturnType<typeof setTimeout>;
 private controller?: AbortController;
 private lastSend = -Infinity;
 private immediate = new Set<string>();
 private waiting = new Map<string, number>();
 constructor(private send: Sender) {}
 bind(attempt: string) {this.serverAttempt = attempt;this.schedule(0);}
 record(event: ClientDiagnostic) {
  if(this.disposed) return;
  const now = Date.now(), marker = `${event.event}:${event.capture_epoch ?? 0}`;
  if(["waiting", "stalled"].includes(event.event)) {
   if(now - (this.waiting.get(marker) ?? -Infinity) < 10000) return;
   this.waiting.set(marker, now);
  }
  const value = {...event, client_seq: ++this.sequence, client_stream_id: this.streamId, client_at: new Date(now).toISOString()};
  if(new TextEncoder().encode(JSON.stringify(value)).length > 4096) {this.dropped++;return;}
  if(this.queue.length + this.flightCount >= 64) {this.queue.shift();this.dropped++;}
  this.queue.push(value);
  const priority = ["error", "first_frame"].includes(event.event) && !this.immediate.has(marker);
  if(priority) this.immediate.add(marker);
  this.schedule(priority ? 0 : Math.max(0, 1000 - (now-this.lastSend)));
 }
 private schedule(delay: number) {
  if(this.disposed || this.flightCount || !this.serverAttempt || !this.queue.length) return;
  if(this.timer && delay>0) return;
  if(this.timer) clearTimeout(this.timer);
  this.timer = setTimeout(()=>{this.timer=undefined;void this.flush();},delay);
 }
 private async flush() {
  if(this.disposed || this.flightCount || !this.serverAttempt || !this.queue.length) return;
  const events: Queued[] = [];
  while(this.queue.length && events.length < 16) {
   const candidate = [...events, this.queue[0]];
   if(new TextEncoder().encode(JSON.stringify({events:candidate,omitted_count:this.dropped})).length > 16384) break;
   events.push(this.queue.shift()!);
  }
  if(!events.length) {this.queue.shift();this.dropped++;this.schedule(1000);return;}
  const body={events,omitted_count:this.dropped}, target=this.serverAttempt;
  this.dropped=0;this.flightCount=events.length;
  let accepted=false;
  for(let attempt=0;attempt<2&&!this.disposed;attempt++) {
   if(attempt) await new Promise<void>(resolve=>setTimeout(resolve,1000));
   if(this.disposed) break;
   this.controller=new AbortController();const timeout=setTimeout(()=>this.controller?.abort(),5000);
   this.lastSend=Date.now();
   try {await this.send(target,body,this.controller.signal);accepted=true;break;}
   catch(error) {if((error as {outcome?:string})?.outcome === "rejected") break;}
   finally {clearTimeout(timeout);}
  }
  this.controller=undefined;this.flightCount=0;
  if(!accepted&&!this.disposed) this.dropped += events.length+body.omitted_count;
  this.schedule(Math.max(0,1000-(Date.now()-this.lastSend)));
 }
 snapshot() {return {queued:this.queue.length,inflight:this.flightCount,omitted_count:this.dropped};}
 dispose() {this.disposed=true;if(this.timer)clearTimeout(this.timer);this.controller?.abort();this.queue=[];this.dropped=0;}
}
