addEventListener("message", e => {
  if (e.source === window && e.origin === location.origin && e.data && e.data.simonPi === "gofile") chrome.runtime.sendMessage({ gofile: e.data.data });
});
