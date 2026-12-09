import React, { useEffect, useState } from "react";
import { View, StyleSheet, FlatList, ScrollView, useWindowDimensions } from "react-native";
import { Appbar, Button, Card, Dialog, IconButton, Portal, Surface, Text, TextInput, useTheme } from "react-native-paper";

import { getCartItems, removeDishFromCart, clearCart, updateCartItemQuantity } from "../storage/cartStorage";
import { getRecommendationPreferences } from "../storage/recommendationPreferences";
import { formatPrice, getCurrencySymbol, getUserCurrencySymbol } from "../utils/price";
import { getText, getLanguageLabel, LANGUAGES, normalizeLanguage } from "../i18n";
import { translateOrder } from "../api";
import FloatingToolbar from "../components/FloatingToolbar";

function singlePrice(value) {
  if (value === null || value === undefined || value === "") return null;
  const text = String(value).trim().replace(/[￥¥$€£]/g, "").replace(/\b(?:usd|cad|aud|cny|rmb|eur|gbp)\b/gi, "").replace(/元/g, "").trim();
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null;
  const cents = Math.round(Number(text) * 100);
  return Number.isSafeInteger(cents) ? cents : null;
}

function currencyFor(item, fallback) {
  const price = String(item.dish?.price || "");
  const explicit = price.match(/(?:USD|CAD|AUD|CNY|RMB|EUR|GBP|[￥¥$€£元])/i)?.[0];
  const currency = explicit || item.dish?.currency || item.menuInfo?.currency || fallback;
  return String(currency).replace(/^(cny|rmb|元|¥)$/i, "￥").replace(/^usd$/i, "$").toUpperCase();
}

export default function CartScreen({ onBack, targetLang, onOpenHistory, onOpenCart, onShare, onGoHome, onOpenSettings, currentUser }) {
  const [items, setItems] = useState([]);
  const [languageDialog, setLanguageDialog] = useState(false);
  const [serverLang, setServerLang] = useState("en");
  const [note, setNote] = useState("");
  const [serverOrder, setServerOrder] = useState(null);
  const [translating, setTranslating] = useState(false);
  const t = getText(targetLang);
  const theme = useTheme();
  const { width, height, fontScale } = useWindowDimensions();
  const compactLayout = width < 390 || fontScale > 1.2;

  useEffect(() => { getCartItems().then(setItems); }, []);

  const sourceLanguage = items.find((item) => item.menuInfo?.source_language)?.menuInfo?.source_language || targetLang;
  const fallbackCurrency = getUserCurrencySymbol() || getCurrencySymbol(sourceLanguage);
  const currencies = new Set(items.map((item) => currencyFor(item, fallbackCurrency)));
  const mixedCurrencies = currencies.size > 1;
  const incomplete = items.some((item) => singlePrice(item.dish?.price) === null);
  const totalCents = items.reduce((sum, item) => sum + (singlePrice(item.dish?.price) ?? 0) * (item.quantity || 1), 0);
  const currency = currencies.values().next().value || fallbackCurrency;

  const showOrder = async () => {
    setTranslating(true);
    const names = items.map((item) => item.dish?.original_name || item.dish?.translated_name || t.common.dishFallback);
    const hashes = [...new Set(items.map((item) => item.menuInfo?.menu_hash).filter(Boolean))];
    const preferences = (await Promise.all(hashes.map(async (hash) => ({
      hash,
      value: await getRecommendationPreferences(hash, currentUser?.id),
    })))).filter((entry) => entry.value);
    const extraTexts = preferences.flatMap(({ value }) => [value.allergies || "", value.taste || ""]);
    const texts = [...names, ...(note.trim() ? [note.trim()] : []), ...extraTexts];
    let translated = texts;
    let failed = false;
    try {
      translated = [];
      for (let index = 0; index < texts.length; index += 80) {
        const batch = texts.slice(index, index + 80);
        const result = await translateOrder(batch, serverLang);
        if (!Array.isArray(result) || result.length !== batch.length) throw new Error("Invalid response");
        translated.push(...result);
      }
    } catch {
      translated = texts;
      failed = true;
    }
    setServerOrder({ names, translated, note: note.trim(), preferences, failed });
    setLanguageDialog(false);
    setTranslating(false);
  };

  if (serverOrder) {
    const serverCatalog = getText(serverLang);
    const serverText = serverCatalog.cart;
    const preferenceStart = items.length + (serverOrder.note ? 1 : 0);
    return (
      <Surface style={[styles.screen, { backgroundColor: theme.colors.background }]}>
        <Appbar.Header style={{ backgroundColor: theme.colors.background }}>
          <Appbar.BackAction onPress={() => setServerOrder(null)} />
          <Appbar.Content title={serverText.showOrder} />
        </Appbar.Header>
        <ScrollView contentContainerStyle={[styles.serverContent, serverLang === "ar" && { direction: "rtl" }]}>
          <Text variant="titleLarge" style={{ color: theme.colors.onSurface }}>{serverText.orderIntroduction}</Text>
          {items.map((item, index) => (
            <View key={item.cartId} style={[styles.serverItem, { borderColor: theme.colors.outlineVariant }]}>
              <Text variant="titleLarge" style={{ color: theme.colors.onSurface }}>{index + 1}. {serverOrder.translated[index]} × {item.quantity || 1}</Text>
              {serverOrder.names[index] !== serverOrder.translated[index] && <Text style={{ color: theme.colors.onSurfaceVariant }}>{serverOrder.names[index]}</Text>}
            </View>
          ))}
          {!!serverOrder.note && <View style={styles.serverItem}>
            <Text variant="titleMedium" style={{ color: theme.colors.onSurface }}>{serverText.specialRequests}</Text>
            <Text variant="bodyLarge" style={{ color: theme.colors.onSurface }}>{serverOrder.translated[items.length]}</Text>
            {serverOrder.note !== serverOrder.translated[items.length] && <Text style={{ color: theme.colors.onSurfaceVariant }}>{serverOrder.note}</Text>}
          </View>}
          {serverOrder.preferences.map(({ hash, value }, index) => {
            const allergies = serverOrder.translated[preferenceStart + index * 2];
            const taste = serverOrder.translated[preferenceStart + index * 2 + 1];
            const dishes = items.filter((item) => item.menuInfo?.menu_hash === hash)
              .map((item) => item.dish?.original_name || item.dish?.translated_name).filter(Boolean);
            return <View key={hash} style={[styles.serverItem, { borderColor: theme.colors.outlineVariant }]}>
              <Text variant="titleMedium" style={{ color: theme.colors.onSurface }}>{serverText.specialRequests}</Text>
              {serverOrder.preferences.length > 1 && <Text style={{ color: theme.colors.onSurfaceVariant }}>{dishes.join(", ")}</Text>}
              {!!value.people && <Text style={{ color: theme.colors.onSurface }}>{serverCatalog.recommend.peopleLabel}: {value.people}</Text>}
              {!!value.budget && <Text style={{ color: theme.colors.onSurface }}>{serverCatalog.recommend.budgetLabel}: {value.budget}</Text>}
              {!!value.diets?.length && <Text style={{ color: theme.colors.onSurface }}>{serverCatalog.recommend.dietLabel}: {value.diets.map((diet) => serverCatalog.dietOptions[diet] || diet).join(", ")}</Text>}
              {!!value.allergies && <Text style={{ color: theme.colors.onSurface }}>{serverCatalog.detail.allergens}: {allergies}{allergies !== value.allergies ? ` (${value.allergies})` : ""}</Text>}
              {!!value.taste && <Text style={{ color: theme.colors.onSurface }}>{serverCatalog.recommend.tasteLabel}: {taste}{taste !== value.taste ? ` (${value.taste})` : ""}</Text>}
            </View>;
          })}
          {serverOrder.failed && <Text style={{ color: theme.colors.error }}>{serverText.translationUnavailable}</Text>}
        </ScrollView>
      </Surface>
    );
  }

  return (
    <Surface style={[styles.screen, { backgroundColor: theme.colors.background }]}>
      <Appbar.Header style={{ backgroundColor: theme.colors.background }}>
        <Appbar.BackAction onPress={onBack || onGoHome} />
        <Appbar.Content title={t.cart.heading} />
        <Appbar.Action icon="delete-outline" accessibilityLabel={t.cart.clear} onPress={async () => { await clearCart(); setItems([]); }} />
      </Appbar.Header>
      <View style={styles.content}>
        <FlatList
          data={items}
          keyExtractor={(item) => item.cartId}
          renderItem={({ item }) => (
            <Card mode="elevated" style={[styles.card, { backgroundColor: theme.colors.surface }]}>
              <Card.Content style={styles.cardContent}>
                <View style={[styles.row, compactLayout && styles.rowCompact]}>
                  <View style={styles.nameBox}>
                    <Text variant="titleMedium" style={[styles.name, { color: theme.colors.onSurface }]}>{item.dish?.translated_name || item.dish?.original_name || t.common.dishFallback}</Text>
                    {!!item.dish?.original_name && item.dish.original_name !== item.dish.translated_name && <Text style={{ color: theme.colors.onSurfaceVariant }}>{item.dish.original_name}</Text>}
                    <Text style={{ color: theme.colors.primary, fontWeight: "700" }}>
                      {formatPrice(item.dish?.price, { sourceLanguage: item.menuInfo?.source_language || sourceLanguage, currency: item.menuInfo?.currency || item.dish?.currency, targetLanguage: targetLang }) || t.cart.priceUnavailable}
                    </Text>
                  </View>
                  <View style={styles.controls}>
                    <IconButton icon="minus-circle-outline" size={22} accessibilityLabel="−" onPress={async () => setItems(await updateCartItemQuantity(item.cartId, (item.quantity || 1) - 1))} />
                    <Text style={{ color: theme.colors.onSurface }}>{item.quantity || 1}</Text>
                    <IconButton icon="plus-circle-outline" size={22} accessibilityLabel="+" onPress={async () => setItems(await updateCartItemQuantity(item.cartId, (item.quantity || 1) + 1))} />
                    <IconButton icon="trash-can-outline" size={20} accessibilityLabel={t.cart.remove} onPress={async () => setItems(await removeDishFromCart(item.cartId))} />
                  </View>
                </View>
              </Card.Content>
            </Card>
          )}
          ListEmptyComponent={<Text style={[styles.empty, { color: theme.colors.onSurfaceVariant }]}>{t.cart.empty}</Text>}
          ListFooterComponent={items.length > 0 && <View style={[styles.summary, { borderColor: theme.colors.outlineVariant }]}>
          <Text variant="titleMedium" style={{ color: theme.colors.onSurface }}>
            {t.cart.subtotalBeforeTax}: {mixedCurrencies ? "—" : `${currency}${(totalCents / 100).toFixed(2)}`}
          </Text>
          {mixedCurrencies && <Text style={{ color: theme.colors.error }}>{t.cart.mixedCurrencies}</Text>}
          {incomplete && <Text style={{ color: theme.colors.onSurfaceVariant }}>{t.cart.incompletePrices}</Text>}
          <Button mode="contained" onPress={() => { setServerLang(normalizeLanguage(sourceLanguage)); setLanguageDialog(true); }}>{t.cart.showServer}</Button>
          </View>}
        />
      </View>
      <FloatingToolbar activeKey="cart" targetLang={targetLang} onGoHome={onGoHome || onBack} onShare={() => onShare && onShare(null, t.cart.shareMessage)} onOpenHistory={onOpenHistory} onOpenCart={onOpenCart} onOpenPreferences={onOpenSettings} />
      <Portal>
        <Dialog visible={languageDialog} onDismiss={() => !translating && setLanguageDialog(false)}>
          <Dialog.Title>{t.cart.serverLanguage}</Dialog.Title>
          <Dialog.ScrollArea style={{ maxHeight: Math.max(80, Math.min(300, height * 0.3)) }}>
            <ScrollView>
              {LANGUAGES.map(({ code, flag }) => <Button key={code} mode={serverLang === code ? "contained-tonal" : "text"} onPress={() => setServerLang(code)}>{flag} {getLanguageLabel(targetLang, code)}</Button>)}
            </ScrollView>
          </Dialog.ScrollArea>
          <Dialog.Content>
            <TextInput mode="outlined" label={t.cart.specialRequestsOptional} value={note} onChangeText={setNote} maxLength={300} multiline style={{ backgroundColor: theme.colors.surface }} />
          </Dialog.Content>
          <Dialog.Actions>
            <Button disabled={translating} onPress={() => setLanguageDialog(false)}>{t.cart.cancelOrderView}</Button>
            <Button loading={translating} disabled={translating} onPress={showOrder}>{t.cart.showOrder}</Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </Surface>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1 },
  content: { flex: 1, paddingHorizontal: 12, paddingTop: 8, alignSelf: "center", width: "100%", maxWidth: 960 },
  card: { borderRadius: 16, marginBottom: 8 },
  cardContent: { paddingVertical: 10 },
  row: { flexDirection: "row", alignItems: "center", gap: 4 },
  rowCompact: { flexDirection: "column", alignItems: "stretch" },
  nameBox: { flex: 1, gap: 2 },
  name: { fontWeight: "700" },
  controls: { flexDirection: "row", alignItems: "center", justifyContent: "flex-end" },
  summary: { paddingVertical: 10, gap: 5, borderTopWidth: StyleSheet.hairlineWidth },
  empty: { textAlign: "center", marginTop: 32 },
  serverContent: { padding: 24, gap: 16 },
  serverItem: { paddingVertical: 12, borderBottomWidth: StyleSheet.hairlineWidth, gap: 4 },
});
