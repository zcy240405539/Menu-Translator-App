import type { Metadata } from "next";
import ContentPageHeader from "@/components/ContentPageHeader";
import { DEFAULT_LANGUAGE, getText } from "@/lib/i18n";

export const metadata: Metadata = {
  title: "Japanese Menu Translator | AI MenuLens",
  description: "Translate a Japanese restaurant menu from a photo, PDF, or link and explore dishes before ordering.",
  alternates: { canonical: "https://aimenu.us.kg/japanese-menu-translator/" },
};

export default function JapaneseMenuTranslatorPage() {
  return (
    <main className="min-h-screen bg-[#fbf8f4] text-gray-950">
      <ContentPageHeader lang={DEFAULT_LANGUAGE} text={getText(DEFAULT_LANGUAGE)} />
      <article className="mx-auto max-w-3xl px-5 py-12">
        <h1 className="text-4xl font-extrabold">Translate a Japanese restaurant menu</h1>
        <p className="mt-6 text-lg leading-8">Upload a clear photo, PDF, or link to see Japanese dish names in your preferred language. AI MenuLens can explain unfamiliar dishes and ingredients and show prices when available.</p>
        <h2 className="mt-10 text-2xl font-bold">How to translate your menu</h2>
        <ol className="mt-4 list-decimal space-y-3 pl-6 leading-8">
          <li>Photograph the complete menu in good light, or choose a PDF or menu link.</li>
          <li>Select Japanese as the source language or use automatic detection, then choose your target language.</li>
          <li>Review the translated dishes and add your choices to the order list.</li>
        </ol>
        <p className="mt-6 leading-8">Check prices and ingredients with restaurant staff. AI translations and ingredient information can be incomplete, and recipes vary.</p>
        <h2 className="mt-10 text-2xl font-bold">Common Japanese menu words</h2>
        <p className="mt-4 leading-8">These examples can help you recognize a menu section or dish. The restaurant&apos;s description and preparation may differ.</p>
        <dl className="mt-4 space-y-3 leading-8">
          <div><dt className="font-bold">定食 (teishoku)</dt><dd>A set meal, often served with rice and side dishes.</dd></div>
          <div><dt className="font-bold">焼き鳥 (yakitori)</dt><dd>Grilled chicken skewers. Sauces and seasonings vary.</dd></div>
          <div><dt className="font-bold">お飲み物 (onomimono)</dt><dd>Drinks or beverages, often used as a menu section heading.</dd></div>
        </dl>
        <h2 className="mt-10 text-2xl font-bold">Tips for a clearer translation</h2>
        <p className="mt-4 leading-8">Include the dish names and prices in the photo, avoid glare, and keep small text in focus. For a multi-page menu, upload the relevant pages and check that the original dish name matches the translation before adding it to your order.</p>
        <a className="mt-8 inline-block rounded-xl bg-purple-700 px-5 py-3 font-bold text-white" href="/">Translate a menu for free</a>
      </article>
    </main>
  );
}
