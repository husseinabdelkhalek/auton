async function refreshStatus() {
  const res = await chrome.runtime.sendMessage({ type: "get_status" });
  const dot = document.getElementById("dot");
  const status = document.getElementById("status");
  const err = document.getElementById("err");
  if (res && res.connected) {
    dot.classList.add("on");
    status.textContent = "متصل";
    err.textContent = `متصل محلياً على 127.0.0.1:${res.port}`;
  } else {
    dot.classList.remove("on");
    status.textContent = "بانتظار Pilot";
    if (res && res.lastError) err.textContent = res.lastError;
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const stored = await chrome.storage.local.get(["pilotPort", "pilotToken"]);
  if (stored.pilotPort) document.getElementById("port").value = stored.pilotPort;
  if (stored.pilotToken) document.getElementById("token").value = stored.pilotToken;
  await refreshStatus();

  document.getElementById("saveBtn").addEventListener("click", async () => {
    const port = Number(document.getElementById("port").value) || 47892;
    const token = document.getElementById("token").value.trim();
    await chrome.storage.local.set({ pilotPort: port, pilotToken: token });
    await chrome.runtime.sendMessage({ type: "reconnect" });
    setTimeout(refreshStatus, 600);
  });
});
