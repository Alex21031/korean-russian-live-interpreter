class PCM16Processor extends AudioWorkletProcessor {
  constructor(){super();this.previous=0;this.index=0;this.next=0;this.ratio=sampleRate/16000;this.buffer=new Int16Array(640);this.count=0;this.energy=0;this.closed=false;
    this.port.onmessage=e=>{if(e.data==='flush'){this.closed=true;this.emit();this.port.postMessage({type:'flushed'});}};}
  emit(){if(!this.count)return;const data=this.buffer.slice(0,this.count);this.port.postMessage({type:'pcm',buffer:data.buffer,level:Math.sqrt(this.energy/this.count)},[data.buffer]);this.count=0;this.energy=0;}
  process(inputs,outputs){for(const output of outputs)for(const channel of output)channel.fill(0);if(this.closed)return false;const samples=inputs[0]&&inputs[0][0];if(!samples)return true;
    for(let k=0;k<samples.length;k++){const current=samples[k];while(this.next<=this.index){const fraction=this.index===0?1:this.next-(this.index-1);let value=this.index===0?current:this.previous+(current-this.previous)*fraction;value=Math.max(-1,Math.min(1,value));this.buffer[this.count++]=Math.round(value*(value<0?32768:32767));this.energy+=value*value;this.next+=this.ratio;if(this.count===640)this.emit();}this.previous=current;this.index++;}return true;}
}
registerProcessor('pcm16',PCM16Processor);
