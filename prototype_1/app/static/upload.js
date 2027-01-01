// Send photos (and PDFs) as soon as they are chosen, with a progress bar (phone photos are several MB each).
for (const box of document.querySelectorAll(".upload")) {
  const inputs = [...box.querySelectorAll("input")];
  const bar = box.querySelector("progress");
  const status = box.querySelector(".status");

  const say = (text, bad = false) => {
    status.hidden = !text;
    status.textContent = text;
    status.className = bad ? "status flash error" : "status";
  };
  const busy = (on) => {
    bar.hidden = !on;
    box.classList.toggle("busy", on);
    box.querySelectorAll("input, button").forEach((i) => { i.disabled = on; });
  };
  const failed = (text) => {
    busy(false);
    inputs.forEach((i) => { i.value = ""; }); // so the same file can be chosen again
    say(text, true);
  };

  function send(files, url) {
    const data = new FormData();
    for (const f of files) data.append("files", f, f.name);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.responseType = "json";
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      bar.value = (100 * e.loaded) / e.total;
      if (e.loaded === e.total) say("Saving…");
    };
    xhr.onerror = () => failed("The upload did not get through. Check the connection and try again.");
    xhr.onload = () => {
      if (xhr.status === 201 && xhr.response?.url) {
        // same address when adding to a receipt: a plain assignment would not reload it
        if (xhr.response.url === location.pathname) location.reload();
        else location.assign(xhr.response.url);
      } else if (xhr.status === 413) failed("These files are too large to send at once. Add fewer at a time.");
      else failed(xhr.response?.error || `The upload failed (${xhr.status}). Please try again.`);
    };
    say(files.length === 1 ? "Uploading…" : `Uploading ${files.length} files…`);
    bar.value = 0;
    busy(true);
    xhr.send(data);
  }

  inputs.forEach((i) => i.addEventListener("change", () => { if (i.files.length) send([...i.files], i.dataset.url || box.dataset.url); }));
}
// coming back with the browser's Back button: the page may still look busy
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
