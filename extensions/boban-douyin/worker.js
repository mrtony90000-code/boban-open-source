import { ConnectionController } from './controller.js';

const controller = new ConnectionController(chrome);
chrome.runtime.onMessageExternal.addListener((message, sender, reply) => {
  controller.external(message, sender).then(reply); return true;
});
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  controller.internal(message, sender).then(reply); return true;
});
chrome.tabs.onRemoved.addListener((id) => controller.tabRemoved(id));
chrome.tabs.onUpdated.addListener((id, change) => controller.tabUpdated(id, change));
