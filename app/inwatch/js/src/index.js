// Public entry of the in-watch Muse relay (ES module; tools/bundle.mjs makes
// a single-file build of this for Glyphix: dist/musedirect.js).
export { createMuseDirect, museDirect, VERSION } from "./muse_direct.js";
export { websocketFactoryConnector, gxwsConnector, pickConnector, headerLines } from "./ws_adapters.js";
export { createJsCryptoProvider, createNativeCryptoProvider, createAutoCryptoProvider, nativeSelfTest, findNativeTrng, NATIVE_NAMES } from "./crypto_provider.js";
export { createRandom, sampleJitter } from "./random.js";
export { saveMp3, playFile, playMp3, DEFAULT_TTS_URI } from "./tts.js";
export { mp3DurationMs, mp3Cut, isMp3, isWav, wavFromPcm } from "./audio.js";
export { LinkSession } from "./link.js";
export { USER_AGENT, SDK_VERSION } from "./muse_api.js";
export { safeError } from "./redact.js";
export { NoiseXXInitiator } from "./noise.js";
export { default as NoiseCrypto } from "./noisecrypto.js";
export * as bytes from "./bytes.js";
