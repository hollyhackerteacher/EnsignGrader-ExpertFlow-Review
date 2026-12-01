"use strict";

const canvasMaxArchiveBytes = 10 * 1024 ** 2;
const canvasMaxPageBytes = 256 * 1024;
const canvasMaxPages = 100;

function canvasStorageKey(batchId) {
  return `ensign-canvas-names:${batchId}`;
}

function canvasDisplayName(batchId, row, fallback) {
  if (!batchId || !Number.isInteger(row)) return fallback;
  try {
    const names = JSON.parse(localStorage.getItem(canvasStorageKey(batchId)));
    return names?.[row] || fallback;
  } catch {
    return fallback;
  }
}

function saveCanvasNames(batchId, names) {
  try {
    localStorage.setItem(canvasStorageKey(batchId), JSON.stringify(names));
  } catch {
    throw new Error("This browser could not save the Canvas names. Enable site storage and try again.");
  }
}

function parseCanvasPage(name, bytes, screenshots = false) {
  // Template contents stay inert. Read text and hrefs, then discard the HTML.
  const page = document.createElement("template");
  page.innerHTML = new TextDecoder().decode(bytes);
  const heading = (page.content.querySelector("h1") || page.content.querySelector("title"))?.textContent || "";
  const separator = heading.lastIndexOf(":");
  const fallback = name.split("/").at(-1).replace(/_(?:late_)?\d+(?:_.*)?\.html?$/i, "");
  const student = (separator >= 0 && heading.slice(separator + 1).trim()) || fallback || "Unnamed submission";
  const nameForReview = student.replace(/\s+/g, " ").slice(0, 120);
  if (screenshots) {
    const refs = [...page.content.querySelectorAll("img[src]")].map(image =>
      image.getAttribute("src").match(/(?:^|\/)files\/(\d+)(?:[/?#]|$)/)?.[1] ?? null);
    for (const node of page.content.querySelectorAll("h1,title,script,style,template")) node.remove();
    const text = page.content.textContent.trim().replace(/\s+/g, " ").slice(0, 8000);
    return {name: nameForReview, text, refs};
  }
  const links = new Map();
  for (const anchor of page.content.querySelectorAll("a[href]")) {
    const raw = anchor.getAttribute("href").trim();
    const address = /^(?:\/\/)?(?:www\.|m\.)?(?:youtube\.com|youtu\.be|loom\.com|drive\.google\.com|docs\.google\.com)(?=[/?#])/i.test(raw)
      ? `https://${raw.replace(/^\/\//, "")}` : raw;
    try {
      const link = new URL(address);
      if (link.protocol !== "https:" || link.username || link.password || link.port) continue;
      const host = link.hostname.toLowerCase();
      link.hash = "";
      let normalized = link.href;
      const youtube = host === "youtu.be" || /(?:^|\.)(?:youtube\.com|youtube-nocookie\.com)$/.test(host);
      const loom = host === "loom.com" || host === "www.loom.com";
      if (youtube) {
        const id = link.pathname === "/watch" ? link.searchParams.get("v") : link.pathname.match(
          host === "youtu.be" ? /^\/([\w-]{11})\/?$/ : /^\/(?:shorts|embed|live)\/([\w-]{11})\/?$/,
        )?.[1];
        if (!/^[A-Za-z0-9_-]{11}$/.test(id || "")) continue;
        normalized = `https://www.youtube.com/watch?v=${id}`;
      } else if (loom) {
        const id = link.pathname.match(/^\/(?:share|embed)\/([a-f0-9]{32})\/?$/i)?.[1];
        if (!id) continue;
        normalized = `https://www.loom.com/share/${id.toLowerCase()}`;
      }
      const drive = host === "drive.google.com" || host === "docs.google.com";
      const known = youtube || loom || drive || /\.(?:mp4|mov|webm|mkv)$/i.test(link.pathname);
      links.set(normalized, known);
    } catch {
      // A relative site link or malformed address is not a recording.
    }
  }
  const recognized = [...links.entries()].filter(([, known]) => known).map(([link]) => link);
  const driveLink = address => ["drive.google.com", "docs.google.com"].includes(new URL(address).hostname);
  const accepted = recognized.filter(link => !driveLink(link));
  const rejected = recognized.find(driveLink);
  const choices = accepted.length ? accepted : rejected ? [rejected] : [...links.keys()];
  return {
    name: nameForReview,
    recording: choices.length === 1 ? {link: choices[0]} : {problem: choices.length ? "multiple" : "missing"},
  };
}

function screenshotPayload(bytes, format) {
  let raw = "";
  for (let index = 0; index < bytes.length; index += 8192) {
    raw += String.fromCharCode(...bytes.subarray(index, index + 8192));
  }
  return {format, content: btoa(raw)};
}

async function readCanvasArchive(file, submissionType = "recording") {
  if (!file || !/\.zip$/i.test(file.name) || file.size > canvasMaxArchiveBytes) {
    throw new Error("Choose a Canvas submissions ZIP up to 10 MB.");
  }
  const reader = new zip.ZipReader(new zip.BlobReader(file), {useWebWorkers: false});
  const submissions = [];
  const screenshots = submissionType === "screenshots";
  const owners = new Map();
  let imageBytes = 0;
  let scanned = 0;
  try {
    for await (const entry of reader.getEntriesGenerator()) {
      if (++scanned > 1000) throw new Error("too many");
      const name = entry.filename.replaceAll("\\", "/");
      if (entry.directory || name.startsWith("__MACOSX/")) continue;
      const page = /\.html?$/i.test(name);
      const image = screenshots && name.match(/\.(png|jpe?g)$/i);
      if (!page && !image) continue;
      const basename = name.split("/").at(-1);
      const identity = basename.match(/^(.+?)_(?:late_)?(\d+)_(.*)$/i);
      const owner = identity?.[2] ?? basename;
      if ((page && entry.uncompressedSize > canvasMaxPageBytes)
          || (image && (entry.uncompressedSize > 4 * 1024 ** 2
                       || (imageBytes += entry.uncompressedSize) > canvasMaxArchiveBytes))) {
        throw new Error("too large");
      }
      if (submissions.length === canvasMaxPages || (!owners.has(owner) && owners.size === canvasMaxPages)) {
        throw new Error("too many");
      }
      const bytes = new Uint8Array(entry.uncompressedSize);
      let read = 0;
      await entry.getData(new WritableStream({write(chunk) {
        if (read + chunk.length > bytes.length) throw new Error("too large");
        bytes.set(chunk, read);
        read += chunk.length;
      }}), {useWebWorkers: false, checkSignature: true});
      if (read !== bytes.length) throw new Error("size mismatch");
      if (!screenshots) {
        submissions.push({...parseCanvasPage(name, bytes), canvasId: identity?.[2]});
        continue;
      }
      if (!owners.has(owner)) owners.set(owner, {name: identity?.[1] || basename, canvasId: identity?.[2], images: []});
      const group = owners.get(owner);
      if (page) {
        if (group.page) throw new Error("duplicate page");
        group.page = parseCanvasPage(name, bytes, true);
      } else {
        const id = identity?.[3].match(/^(\d+)_/)?.[1];
        group.images.push({id, payload: screenshotPayload(bytes, /png/i.test(image[1]) ? "png" : "jpg")});
        if (group.images.length > 8) throw new Error("too many images");
      }
    }
  } catch (error) {
    if (error.message === "too many") throw new Error(`Import up to ${canvasMaxPages} Canvas submissions per ZIP.`);
    if (error.message === "too many images") throw new Error("Import up to eight screenshots per student.");
    if (error.message === "too large") throw new Error("The ZIP contains more submission data than can be imported.");
    throw new Error("Choose a readable Canvas submissions ZIP.");
  } finally {
    await reader.close();
  }
  if (screenshots) {
    if (!owners.size) throw new Error("The ZIP contains no Canvas submission pages or PNG/JPEG screenshots.");
    return [...owners.values()].map(({name, canvasId, page, images}) => ({
      name: page?.name || name,
      canvasId,
      recording: {
        text: page?.text || "",
        images: images.map(image => image.payload),
        unavailable: page?.refs.some(ref => !ref || !images.some(image => image.id === ref)) ?? false,
      },
    }));
  }
  if (!submissions.length) throw new Error("The ZIP has no Canvas HTML submission pages.");
  return submissions;
}
