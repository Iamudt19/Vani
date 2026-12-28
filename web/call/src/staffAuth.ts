let staffToken = "";

export function getStaffToken(){
  return staffToken;
}

export function setStaffToken(value:string){
  staffToken=value.trim();
}

export function staffFetch(input:RequestInfo|URL,init:RequestInit={}){
  const headers=new Headers(init.headers);
  if(staffToken)headers.set("Authorization",`Bearer ${staffToken}`);
  return fetch(input,{...init,headers});
}
