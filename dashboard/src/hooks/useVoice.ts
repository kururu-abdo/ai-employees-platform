import { useEffect, useRef, useState } from "react";
type Recognition = {
  lang: string;
  start(): void;
  abort(): void;
  stop(): void;
  onresult: (event: {
    results: ArrayLike<ArrayLike<{ transcript: string }>>;
  }) => void;
  onerror: () => void;
  onend: () => void;
};
type SpeechWindow = Window & {
  SpeechRecognition?: new () => Recognition;
  webkitSpeechRecognition?: new () => Recognition;
};
export function useVoice(onText: (text: string) => void) {
  const browser = window as SpeechWindow;
  const Engine = browser.SpeechRecognition || browser.webkitSpeechRecognition;
  const recognition = useRef<Recognition | null>(null);
  const speech = useRef<SpeechSynthesisUtterance | null>(null);
  const [listening, setListening] = useState(false),
    [speaking, setSpeaking] = useState(false),
    [error, setError] = useState(""),
    [language, setLanguage] = useState("ar-SA");
  function stop() {
    const current = recognition.current;
    recognition.current = null;
    current?.abort();
    if (speech.current) {
      speech.current = null;
      window.speechSynthesis.cancel();
    }
    setListening(false);
    setSpeaking(false);
  }
  useEffect(() => () => stop(), []);
  function listen() {
    if (!Engine) return;
    if (recognition.current) {
      recognition.current.stop();
      return;
    }
    stop();
    setError("");
    try {
      const r = new Engine();
      recognition.current = r;
      r.lang = language;
      r.onresult = (e) => {
        if (recognition.current === r)
          onText(e.results[0][0].transcript.slice(0, 4000));
      };
      r.onend = () => {
        if (recognition.current === r) {
          recognition.current = null;
          setListening(false);
        }
      };
      r.onerror = () => {
        if (recognition.current === r) {
          setError("تعذّر التقاط الصوت. تحقق من إذن الميكروفون والاتصال.");
          r.onend();
        }
      };
      setListening(true);
      r.start();
    } catch {
      stop();
      setError("تعذّر بدء الإملاء الصوتي");
    }
  }
  function speak(text: string) {
    stop();
    setError("");
    const utterance = new SpeechSynthesisUtterance(
      text.replace(/\[kb-[^\]]+\]/g, ""),
    );
    speech.current = utterance;
    utterance.lang = language;
    utterance.onend = () => {
      if (speech.current === utterance) {
        speech.current = null;
        setSpeaking(false);
      }
    };
    utterance.onerror = () => {
      if (speech.current === utterance) {
        speech.current = null;
        setSpeaking(false);
        setError("تعذّر تشغيل الصوت باللغة المختارة");
      }
    };
    setSpeaking(true);
    window.speechSynthesis.speak(utterance);
  }
  return {
    stop,
    listen,
    speak,
    listening,
    speaking,
    language,
    setLanguage,
    error,
    canListen: !!Engine,
    canSpeak: !!window.speechSynthesis && !!window.SpeechSynthesisUtterance,
  };
}
