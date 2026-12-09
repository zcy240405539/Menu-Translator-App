"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Accessibility } from "lucide-react";

type Appearance = "system" | "light" | "dark";

export default function AppearanceControls() {
  const [appearance, setAppearance] = useState<Appearance>("system");
  const [accessible, setAccessible] = useState(false);
  const [chinese, setChinese] = useState(false);
  const [ready, setReady] = useState(false);
  const [headerSlot, setHeaderSlot] = useState<HTMLElement | null>(null);

  useEffect(() => {
    const updateSlot = () => setHeaderSlot(document.getElementById("appearance-controls-slot"));
    const observer = new MutationObserver(updateSlot);
    observer.observe(document.body, { childList: true, subtree: true });
    queueMicrotask(updateSlot);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    let active = true;
    const updateLanguage = () => setChinese(document.documentElement.lang.toLowerCase().startsWith("zh"));
    const observer = new MutationObserver(updateLanguage);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
    queueMicrotask(() => {
      if (!active) return;
      try {
        const saved = localStorage.getItem("menu-web-appearance");
        if (saved === "light" || saved === "dark") setAppearance(saved);
        setAccessible(localStorage.getItem("menu-web-accessible") === "true");
      } catch { /* Settings still work for this visit. */ }
      updateLanguage();
      setReady(true);
    });
    return () => { active = false; observer.disconnect(); };
  }, []);

  useEffect(() => {
    if (!ready) return;
    const media = typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    const apply = () => {
      const hour = new Date().getHours();
      const systemDark = media && media.media !== "not all" ? media.matches : hour >= 19 || hour < 7;
      document.documentElement.classList.toggle("dark", appearance === "dark" || (appearance === "system" && systemDark));
    };
    apply();
    document.documentElement.classList.toggle("accessible-mode", accessible);
    try {
      localStorage.setItem("menu-web-appearance", appearance);
      localStorage.setItem("menu-web-accessible", String(accessible));
    } catch { /* Settings still work for this visit. */ }
    media?.addEventListener?.("change", apply);
    const timer = window.setInterval(apply, 60_000);
    return () => { media?.removeEventListener?.("change", apply); window.clearInterval(timer); };
  }, [appearance, accessible, ready]);

  const controls = (
    <section className={`appearance-controls${headerSlot ? " in-header" : ""}`} aria-label={chinese ? "显示和无障碍设置" : "Display and accessibility settings"}>
      <details>
        <summary aria-label={chinese ? "显示与无障碍设置" : "Display and accessibility settings"} title={chinese ? "显示与无障碍设置" : "Display and accessibility settings"}>
          <Accessibility aria-hidden="true" size={20} />
        </summary>
        <div className="appearance-options">
          <label htmlFor="web-appearance">{chinese ? "外观" : "Appearance"}</label>
          <select id="web-appearance" value={appearance} onChange={(event) => setAppearance(event.target.value as Appearance)}>
            <option value="system">{chinese ? "跟随系统" : "System"}</option>
            <option value="light">{chinese ? "浅色" : "Light"}</option>
            <option value="dark">{chinese ? "深色" : "Dark"}</option>
          </select>
          <label className="appearance-checkbox">
            <input type="checkbox" checked={accessible} onChange={(event) => setAccessible(event.target.checked)} />
            {chinese ? "无障碍阅读：放大文字、增强焦点并减少动画" : "Accessible reading: larger text, clearer focus and reduced motion"}
          </label>
        </div>
      </details>
    </section>
  );
  return headerSlot ? createPortal(controls, headerSlot) : controls;
}
