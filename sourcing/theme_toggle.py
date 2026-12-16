"""Compact theme switch backed by Streamlit's own Light/Dark menu choices.

Streamlit 1.66 exposes no Python setter for a per-browser theme. This small
CCv2 bridge activates the native menu items, preserving its browser preference
and all native/component theme colours without changing global configuration.
"""
import streamlit as st


def render():
    component = st.components.v2.component('sourcing_theme_switch', html=HTML, css=CSS, js=JS)
    with st.container(key='theme_toggle', width='content'):
        component(key='theme_switch', width=58, height=34, data={'mode': st.context.theme.type, 'css': CSS},
                  on_changed_change=lambda: None)


HTML = '''<button type="button" role="switch" aria-label="Dark mode" aria-checked="false">
<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/></svg>
<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 15A8.5 8.5 0 0 1 9 4a8.5 8.5 0 1 0 11 11Z"/></svg>
</button>'''

CSS = '''
button { position:relative; display:flex; align-items:center; justify-content:space-around;
 width:58px; height:34px; padding:4px; border:1px solid var(--st-border-color); border-radius:20px;
 background:var(--st-background-color); color:var(--st-text-color); cursor:pointer; }
button::before { content:''; position:absolute; inset:3px auto 3px 3px; width:26px; border-radius:50%;
 background:color-mix(in srgb,var(--st-primary-color) 20%,var(--st-background-color)); transition:transform .15s ease; }
button[aria-checked="true"]::before { transform:translateX(24px); }
button:focus-visible { outline:2px solid var(--st-primary-color); outline-offset:2px; }
button:disabled { cursor:wait; }
svg { z-index:1; width:17px; height:17px; fill:none; stroke:currentColor; stroke-width:1.7; stroke-linecap:round; stroke-linejoin:round; }
'''

JS = '''
export default function ({parentElement, setTriggerValue, data}) {
  parentElement.sourcingThemeCleanup?.();
  const template = parentElement.querySelector('button');
  const button = template.cloneNode(true);
  template.tabIndex = -1;
  template.setAttribute('aria-hidden', 'true');
  button.tabIndex = 0;
  button.removeAttribute('aria-hidden');
  // A body-level portal keeps the control above Streamlit's fixed toolbar;
  // its normal main-content stacking context cannot overlap that toolbar.
  document.getElementById('sourcing-theme-control')?.remove();
  const portal = document.createElement('div');
  portal.id = 'sourcing-theme-control';
  portal.style.cssText = 'position:fixed;top:13px;right:52px;z-index:1000001;';
  const shadow = portal.attachShadow({mode:'open'});
  const style = document.createElement('style');
  style.textContent = data.css;
  shadow.append(style, button);
  document.body.appendChild(portal);
  const probe = document.createElement('span');
  parentElement.appendChild(probe);
  const app = document.querySelector('.stApp');
  let menuObserver, timer;
  const isDark = () => {
    const rgb = getComputedStyle(button).backgroundColor.match(/[\\d.]+/g)?.map(Number) || [255,255,255];
    return rgb[0]*.2126 + rgb[1]*.7152 + rgb[2]*.0722 < 128;
  };
  const sync = () => {
    // Native theme tokens update before Python's read-only theme context. Keep
    // the app-owned header/home styles in step on switches and page reloads.
    const tokens = getComputedStyle(probe);
    for (const name of ['background-color','secondary-background-color','text-color','primary-color','border-color','green-color']) {
      const value = tokens.getPropertyValue('--st-' + name).trim();
      if (value) document.documentElement.style.setProperty('--st-' + name, value);
    }
    const dark = isDark();
    button.setAttribute('aria-checked', String(dark));
    button.title = dark ? 'Switch to light mode' : 'Switch to dark mode';
  };
  sync();
  const themeObserver = new MutationObserver(() => requestAnimationFrame(sync));
  themeObserver.observe(app, {attributes:true, attributeFilter:['class','style']});
  button.onclick = () => {
    if (button.disabled) return;
    const mode = isDark() ? 'Light' : 'Dark';
    button.disabled = true;
    const finish = () => {
      menuObserver?.disconnect();
      clearTimeout(timer);
      button.disabled = false;
    };
    const choose = () => {
      const menu = document.querySelector('[role="menu"][aria-label="Main menu"]');
      const choice = menu?.querySelector('[data-testid="stMainMenuItem-theme-' + mode + '"]');
      if (!choice) return false;
      choice.click();
      finish();
      requestAnimationFrame(() => {
        const nativeMenu = document.querySelector('button[aria-label="Main menu"]');
        if (nativeMenu?.getAttribute('aria-expanded') === 'true') nativeMenu.click();
        sync();
        setTriggerValue('changed', mode.toLowerCase());
      });
      return true;
    };
    if (choose()) return;
    const nativeMenu = document.querySelector('button[aria-label="Main menu"]');
    if (!nativeMenu) { finish(); return; }
    menuObserver = new MutationObserver(choose);
    menuObserver.observe(document.body, {childList:true, subtree:true});
    timer = setTimeout(finish, 2000);
    nativeMenu.click();
    choose();
  };
  const cleanup = () => { themeObserver.disconnect(); menuObserver?.disconnect(); clearTimeout(timer); button.onclick = null; portal.remove(); probe.remove(); };
  parentElement.sourcingThemeCleanup = cleanup;
  return cleanup;
}
'''
