// Keep playback controls local. Repeating a reply must never repeat a database action.
export function normalized(text:string){
  return text.toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu," ").trim();
}

export function command(text:string){
  const q=normalized(text).replace(/^please | please$/g,"");
  if(/^(end (the )?call|hang up|disconnect the call|कॉल (बंद करो|काट दो)|call (band karo|kaat do))$/.test(q))return "end";
  if(/^(wait|hold on|pause|stop speaking|one moment|एक मिनट|रुकिए|ek minute|ruko zara)$/.test(q))return "pause";
  if(/^(repeat( that| please| the answer)?|say (that|it) again|can you repeat( that)?|pardon|फिर से बोलो|दोहराइए|दोहराओ|phir se bolo|dobara bolo)$/.test(q))return "repeat";
  if(/^(slow down|speak (more )?slowly|speak slower|slower|धीरे बोलो|धीरे बोलिए|dheere bolo)$/.test(q))return "slower";
  if(/^(speed up|speak faster|faster|तेज बोलो|तेज़ बोलो|tez bolo)$/.test(q))return "faster";
}

export function resemblesPlayback(text:string,reply:string){
  const heard=normalized(text),spoken=normalized(reply);
  if(!heard||!spoken)return false;
  if((' '+spoken+' ').includes(' '+heard+' '))return true;
  const words=heard.split(' ');
  const known=new Set(spoken.split(' '));
  return words.length>=4 && words.filter(w=>known.has(w)).length/words.length>=.8;
}
