// Appearance boot script (docs/APPEARANCE.md): paints the cached look before the first frame. It defines
// window.__lumioApplyAppearance, which app/appearance.ts calls whenever settings change. No imports: the layout
// inlines it as text.

/** Runs first thing in <body>, before anything paints. Keep it dependency-free plain JavaScript. */
export const BOOT_SCRIPT = `(function(){var K="lumio.appearance.v1",cur=null,ob=null;
function md(){return document.body.classList.contains("app-dark")?"dark":"light";}
function paint(){if(!cur)return;var s=document.body.style,m=md(),on=cur[m]||{},off=cur[m==="dark"?"light":"dark"]||{},k;for(k in off)if(!(k in on))s.removeProperty(k);for(k in on)s.setProperty(k,on[k]);}
function apply(c){var h=document.documentElement,b=document.body.style,p=cur||{},k,i;
for(k in p.root||{})h.style.removeProperty(k);for(k in p.body||{})b.removeProperty(k);for(k in p.light||{})b.removeProperty(k);for(k in p.dark||{})b.removeProperty(k);(p.cls||[]).forEach(function(x){h.classList.remove(x);});
cur=c||{};for(k in cur.root||{})h.style.setProperty(k,cur.root[k]);for(k in cur.body||{})b.setProperty(k,cur.body[k]);(cur.cls||[]).forEach(function(x){h.classList.add(x);});
h.setAttribute("data-bg",cur.bg||"mesh");var f=cur.fonts||[];for(i=0;i<f.length;i++){if(!document.querySelector('link[data-ap-font="'+f[i]+'"]')){var l=document.createElement("link");l.rel="stylesheet";l.href=f[i];l.setAttribute("data-ap-font",f[i]);document.head.appendChild(l);}}
paint();if(!ob){ob=new MutationObserver(paint);ob.observe(document.body,{attributes:true,attributeFilter:["class"]});}}
window.__lumioApplyAppearance=apply;try{var r=localStorage.getItem(K);if(r){var d=JSON.parse(r);if(d&&d.applied)apply(d.applied);}}catch(e){}})();`;
