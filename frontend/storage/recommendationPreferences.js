import AsyncStorage from "@react-native-async-storage/async-storage";

function preferencesKey(menuHash, userId) {
  return `recommendation_preferences:${encodeURIComponent(userId || "guest")}:${encodeURIComponent(menuHash || "")}`;
}

export async function saveRecommendationPreferences(menuHash, userId, preferences) {
  if (!menuHash) return;
  await AsyncStorage.setItem(preferencesKey(menuHash, userId), JSON.stringify(preferences));
}

export async function getRecommendationPreferences(menuHash, userId) {
  if (!menuHash) return null;
  try {
    const value = await AsyncStorage.getItem(preferencesKey(menuHash, userId));
    return value ? JSON.parse(value) : null;
  } catch {
    return null;
  }
}
