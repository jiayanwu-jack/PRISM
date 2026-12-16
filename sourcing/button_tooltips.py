"""Limit native button help to hover or visible keyboard focus.

Streamlit 1.66 retains help for any focused trigger, including mouse clicks
and focus restored from a dialog. Keep that focus intact, but hide its tooltip
once the pointer leaves. Native Escape handling and keyboard help still work.
"""
import streamlit as st


JS = r'''
export default function() {
  const style = document.createElement('style');
  style.textContent = '[data-prism-inactive-tooltip] { visibility: hidden !important; }';
  document.head.appendChild(style);
  const owners = new Map();
  let frame, timer, restoredFromDialog = false;
  // Keep modality through component rerenders. Escape dismisses a modal but
  // does not turn its original mouse click into keyboard navigation.
  const mode = document.body.dataset;
  const pointer = () => { delete mode.prismTooltipKeyboard; schedule(); };
  const keyboard = event => {
    if (['Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) {
      mode.prismTooltipKeyboard = 'true';
      restoredFromDialog = false;
      schedule();
    }
  };
  const update = () => {
    frame = undefined;
    const dialog = document.querySelector('[role="dialog"]');
    if (dialog) restoredFromDialog = true;
    const linked = new Set();
    for (const trigger of document.querySelectorAll(
      '[data-testid="stTooltipHoverTarget"][aria-describedby], ' +
      '[data-testid="stTooltipErrorHoverTarget"][aria-describedby]'
    )) {
      for (const id of trigger.getAttribute('aria-describedby').split(/\s+/)) {
        const tooltip = document.getElementById(id);
        if (tooltip?.getAttribute('role') !== 'tooltip') continue;
        linked.add(tooltip);
        if (trigger.querySelector('button, a')) owners.set(tooltip, trigger);
      }
    }
    for (const [tooltip, trigger] of owners) {
      if (!tooltip.isConnected) { owners.delete(tooltip); continue; }
      const allowed = dialog ? dialog.contains(trigger) : !restoredFromDialog || mode.prismTooltipKeyboard;
      const active = allowed && trigger.isConnected && (trigger.matches(':hover') ||
        (mode.prismTooltipKeyboard && trigger.matches(':focus-within')));
      tooltip.toggleAttribute('data-prism-inactive-tooltip', !active && !tooltip.matches(':hover'));
    }
    // A rerun can replace a trigger before its portal finishes exiting.
    for (const tooltip of document.querySelectorAll('[role="tooltip"]:has([data-testid="stTooltipContent"])')) {
      if (!linked.has(tooltip)) tooltip.setAttribute('data-prism-inactive-tooltip', '');
    }
  };
  const schedule = () => { if (frame === undefined) frame = requestAnimationFrame(update); };
  const area = event => event.target instanceof Element &&
    event.target.closest('[data-testid="stTooltipHoverTarget"], [role="tooltip"]');
  const enter = event => { if (area(event)) { clearTimeout(timer); schedule(); } };
  // Match native close delay so links inside the help remain reachable.
  const leave = event => {
    if (area(event)) { clearTimeout(timer); timer = setTimeout(schedule, 300); }
  };
  const move = () => {
    if (restoredFromDialog && !document.querySelector('[role="dialog"]')) {
      restoredFromDialog = false;
      schedule();
    }
  };
  const observer = new MutationObserver(schedule);
  observer.observe(document.body, {subtree: true, childList: true,
    attributes: true, attributeFilter: ['aria-describedby']});
  document.addEventListener('pointerdown', pointer, true);
  document.addEventListener('keydown', keyboard, true);
  document.addEventListener('pointerover', enter, true);
  document.addEventListener('pointerout', leave, true);
  document.addEventListener('pointermove', move, true);
  document.addEventListener('focusin', schedule, true);
  document.addEventListener('focusout', schedule, true);
  update();
  return () => {
    observer.disconnect();
    cancelAnimationFrame(frame);
    clearTimeout(timer);
    document.removeEventListener('pointerdown', pointer, true);
    document.removeEventListener('keydown', keyboard, true);
    document.removeEventListener('pointerover', enter, true);
    document.removeEventListener('pointerout', leave, true);
    document.removeEventListener('pointermove', move, true);
    document.removeEventListener('focusin', schedule, true);
    document.removeEventListener('focusout', schedule, true);
    for (const tooltip of document.querySelectorAll('[data-prism-inactive-tooltip]')) {
      tooltip.removeAttribute('data-prism-inactive-tooltip');
    }
    style.remove();
  };
}
'''


def render():
    component = st.components.v2.component('prism_button_tooltips', js=JS)
    component(key='prism_button_tooltips', height=0)
