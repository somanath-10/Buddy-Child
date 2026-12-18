import * as SecureStore from 'expo-secure-store';

const name = 'buddy.signaldesk.fixture-session.v1';
const options = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };

export function readSession() { return SecureStore.getItemAsync(name, options); }
export function saveSession(bearer: string) { return SecureStore.setItemAsync(name, bearer, options); }
export function removeSession() { return SecureStore.deleteItemAsync(name, options); }
