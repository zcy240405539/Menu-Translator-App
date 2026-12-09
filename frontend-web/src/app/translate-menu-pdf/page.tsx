import type { Metadata } from "next";
import ContentPageHeader from "@/components/ContentPageHeader";
import { DEFAULT_LANGUAGE, getText } from "@/lib/i18n";

export const metadata: Metadata = {
  title: "Translate a Restaurant Menu PDF | AI MenuLens",
  description: "Translate a restaurant menu PDF for free and explore dish names, ingredients, and available prices.",
  alternates: { canonical: "https://aimenu.us.kg/translate-menu-pdf/" },
};

export default function TranslateMenuPdfPage() {
  return (
    <main className="min-h-screen bg-[#fbf8f4] text-gray-950">
      <ContentPageHeader lang={DEFAULT_LANGUAGE} text={getText(DEFAULT_LANGUAGE)} />
      <article className="mx-auto max-w-3xl px-5 py-12">
        <h1 className="text-4xl font-extrabold">Translate a restaurant menu PDF</h1>
        <p className="mt-6 text-lg leading-8">Use AI MenuLens to translate a restaurant menu PDF before a trip or while choosing what to order. The results organize dishes with descriptions, ingredients, and prices when available.</p>
        <h2 className="mt-10 text-2xl font-bold">How to translate a PDF menu</h2>
        <ol className="mt-4 list-decimal space-y-3 pl-6 leading-8">
          <li>Save the menu PDF to your device.</li>
          <li>Open the translator, choose the PDF, and select your target language.</li>
          <li>Review the translated dishes and add your choices to the order list.</li>
        </ol>
        <p className="mt-6 leading-8">For scanned PDFs, clear, legible pages help recognition. Confirm ingredients, allergens, and prices directly with restaurant staff.</p>
        <h2 className="mt-10 text-2xl font-bold">Preparing a menu PDF</h2>
        <p className="mt-4 leading-8">Save the restaurant&apos;s menu directly when possible. A PDF can contain selectable text, scanned pages, or both. If a scan is difficult to read, take a clear photo of the relevant page and try that instead.</p>
        <h2 className="mt-10 text-2xl font-bold">Review the translated menu</h2>
        <p className="mt-4 leading-8">Compare each translated dish with its original name and check the price and currency shown by the restaurant. Descriptions can help explain unfamiliar food, while the order list keeps chosen dishes together for the table.</p>
        <a className="mt-8 inline-block rounded-xl bg-purple-700 px-5 py-3 font-bold text-white" href="/">Translate a menu for free</a>
      </article>
    </main>
  );
}
