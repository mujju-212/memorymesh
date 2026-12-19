import { useEffect, useRef, useState } from "react";

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || !window.matchMedia) return false;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Character-by-character typewriter reveal triggered once when the element scrolls into view.
 */
export function useTypewriter(fullText: string, durationMs = 720) {
  const ref = useRef<HTMLHeadingElement | null>(null);
  const [text, setText] = useState<string>(fullText);
  const [typing, setTyping] = useState(false);

  useEffect(() => {
    const el = ref.current;
    if (!el || prefersReducedMotion()) {
      setText(fullText);
      setTyping(false);
      return;
    }

    let timer: number | null = null;
    let doneTimer: number | null = null;
    let started = false;

    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting || started) continue;
          started = true;
          io.disconnect();

          setText("");
          setTyping(true);
          let idx = 0;
          const stepMs = Math.max(16, Math.min(32, Math.round(durationMs / Math.max(1, fullText.length))));

          timer = window.setInterval(() => {
            idx += 1;
            setText(fullText.slice(0, idx));
            if (idx >= fullText.length) {
              if (timer !== null) window.clearInterval(timer);
              doneTimer = window.setTimeout(() => setTyping(false), 320);
            }
          }, stepMs);
        }
      },
      { threshold: 0.2 }
    );

    io.observe(el);

    return () => {
      io.disconnect();
      if (timer !== null) window.clearInterval(timer);
      if (doneTimer !== null) window.clearTimeout(doneTimer);
    };
  }, [fullText, durationMs]);

  return { ref, text, typing };
}

/**
 * Adds `.in` class to all `.mm-blur-reveal` descendants inside a container as they scroll into view.
 */
export function useBlurRevealContainer() {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const root = containerRef.current;
    if (!root) return;

    const targets = Array.from(root.querySelectorAll<HTMLElement>(".mm-blur-reveal"));
    if (prefersReducedMotion()) {
      targets.forEach((t) => t.classList.add("in"));
      return;
    }

    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting && entry.boundingClientRect.top > window.innerHeight) continue;
          entry.target.classList.add("in");
          io.unobserve(entry.target);
        }
      },
      { threshold: 0.04, rootMargin: "0px 0px -20px 0px" }
    );

    targets.forEach((t) => io.observe(t));
    return () => io.disconnect();
  }, []);

  return containerRef;
}
