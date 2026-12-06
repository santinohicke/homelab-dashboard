import React, { useState, useRef, useCallback } from "react";
import {
  Share2, UploadCloud, Copy, Check, File, Trash2, Send,
  RefreshCw, FileText, Download, Clock
} from "lucide-react";
import {
  PageHeader, ActionButton, StatusBadge, EmptyState, ErrorState, NoticeBanner
} from "./components/ui/index.js";
import { fetchJson, formatApiError, useVisibilityPolling } from "./utils/polling.js";

const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;

function getDeviceLabel() {
  const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
  if (/iPhone/i.test(ua)) return "iPhone";
  if (/iPad/i.test(ua)) return "iPad";
  if (/Android/i.test(ua)) return "Android";
  if (/Windows/i.test(ua)) return "Windows";
  if (/Macintosh/i.test(ua)) return "Mac";
  return "Navegador web";
}

function formatSize(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function DropZone() {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [textInput, setTextInput] = useState("");
  const [sendingText, setSendingText] = useState(false);
  const [copiedId, setCopiedId] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState("");
  const [isDragOver, setIsDragOver] = useState(false);
  const [feedback, setFeedback] = useState(null);

  const fileInputRef = useRef(null);

  const loadItems = useCallback(async (signal) => {
    try {
      const res = await fetchJson("/api/v1/dropzone/items", { signal });
      if (!res.ok) {
        setError(formatApiError(res.status, res.data));
        setLoading(false);
        return;
      }
      setItems(Array.isArray(res.data?.items) ? res.data.items : []);
      setError(null);
      setLoading(false);
    } catch (err) {
      if (err.name === "AbortError") return;
      setError("No se pudo conectar con DropZone.");
      setLoading(false);
    }
  }, []);

  useVisibilityPolling(loadItems, 6000, true);

  const handleSendText = async (e) => {
    if (e) e.preventDefault();
    if (!textInput.trim() || sendingText) return;
    setSendingText(true);
    setFeedback(null);
    try {
      const res = await fetchJson("/api/v1/dropzone/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: textInput.trim(),
          sender: getDeviceLabel(),
        }),
      });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setTextInput("");
      setFeedback({ tone: "success", text: "Texto compartido en el portapapeles." });
      loadItems();
    } catch (err) {
      setFeedback({ tone: "danger", text: `Error al enviar texto: ${err.message}` });
    } finally {
      setSendingText(false);
    }
  };

  const uploadFile = async (file) => {
    if (!file || uploading) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setFeedback({
        tone: "danger",
        text: `El archivo "${file.name}" (${formatSize(file.size)}) supera el límite de 25 MB.`,
      });
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }

    setUploading(true);
    setFeedback(null);
    setUploadStatus(`Leyendo ${file.name} (${formatSize(file.size)})...`);

    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Error al leer el archivo local."));
        reader.readAsDataURL(file);
      });

      const base64Data = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      setUploadStatus(`Subiendo ${file.name} (${formatSize(file.size)})...`);

      const res = await fetchJson("/api/v1/dropzone/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: file.name,
          content_base64: base64Data,
          sender: getDeviceLabel(),
        }),
      });

      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setFeedback({ tone: "success", text: res.data?.message || `Archivo "${file.name}" subido.` });
      loadItems();
    } catch (err) {
      setFeedback({ tone: "danger", text: `Error al subir archivo: ${err.message}` });
    } finally {
      setUploading(false);
      setUploadStatus("");
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleFileChange = (e) => {
    const file = e.target.files?.[0];
    if (file) uploadFile(file);
  };

  const handleDragOver = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!isDragOver) setIsDragOver(true);
  };

  const handleDragLeave = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragOver(false);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragOver(false);
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadFile(file);
  };

  const handleCopyText = async (id, text) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 1800);
    } catch {
      setFeedback({ tone: "danger", text: "No se pudo copiar al portapapeles." });
    }
  };

  const handleDelete = async (id) => {
    setFeedback(null);
    try {
      const res = await fetchJson("/api/v1/dropzone/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setItems((prev) => prev.filter((item) => item.id !== id));
    } catch (err) {
      setFeedback({ tone: "danger", text: `No se pudo eliminar: ${err.message}` });
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        icon={Share2}
        title="DropZone"
        subtitle="Portapapeles compartido y transferencia local de archivos (hasta 25 MB)"
        meta={`${items.length} ${items.length === 1 ? "elemento" : "elementos"}`}
        actions={
          <ActionButton
            variant="ghost"
            icon={RefreshCw}
            loading={loading}
            onClick={() => loadItems()}
          >
            Actualizar
          </ActionButton>
        }
      />

      {feedback && (
        <NoticeBanner tone={feedback.tone} onClose={() => setFeedback(null)}>
          {feedback.text}
        </NoticeBanner>
      )}

      {/* Formularios: Texto + Archivo */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <form
          onSubmit={handleSendText}
          className="hl-surface rounded-2xl p-4 sm:p-5 flex flex-col justify-between gap-4"
        >
          <div className="space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="dropzone-text" className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
                <Copy className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>Portapapeles compartido</span>
              </label>
              <span className="text-xs text-[var(--text-muted)]">{getDeviceLabel()}</span>
            </div>
            <textarea
              id="dropzone-text"
              value={textInput}
              onChange={(e) => setTextInput(e.target.value)}
              placeholder="Pegá texto, un enlace o un comando para abrirlo en otro dispositivo..."
              rows={4}
              className="w-full p-3.5 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none resize-none font-mono"
            />
          </div>

          <div className="flex justify-end">
            <ActionButton
              type="submit"
              variant="primary"
              icon={Send}
              loading={sendingText}
              disabled={!textInput.trim()}
            >
              {sendingText ? "Enviando..." : "Compartir texto"}
            </ActionButton>
          </div>
        </form>

        <div className="hl-surface rounded-2xl p-4 sm:p-5 flex flex-col justify-between gap-4">
          <div className="space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
                <UploadCloud className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>Subir archivo</span>
              </div>
              <StatusBadge tone="neutral">Máx. 25 MB</StatusBadge>
            </div>

            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileChange}
              className="hidden"
              aria-label="Seleccionar archivo para subir"
            />

            <button
              type="button"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
              className={`w-full min-h-[144px] rounded-xl border-2 border-dashed p-5 flex flex-col items-center justify-center gap-2 transition-colors cursor-pointer disabled:opacity-60 ${
                isDragOver
                  ? "border-[var(--accent-primary)] bg-[var(--accent-soft-bg)]"
                  : "border-[var(--border-default)] bg-[var(--bg-canvas)]/60 hover:border-[var(--accent-primary)]"
              }`}
            >
              <UploadCloud className="w-7 h-7 text-[var(--accent-primary)]" aria-hidden="true" />
              <span className="text-sm font-medium text-[var(--text-primary)]">
                {isDragOver
                  ? "Soltá el archivo para subirlo"
                  : "Tocá para elegir o arrastrá un archivo"}
              </span>
              <span className="text-xs text-[var(--text-muted)]">
                Fotos, PDFs o documentos en tu red local
              </span>
            </button>
          </div>

          {uploading && (
            <div className="flex items-center gap-2 text-xs text-[var(--accent-soft-text)]">
              <RefreshCw className="w-3.5 h-3.5 animate-spin shrink-0" aria-hidden="true" />
              <span className="truncate">{uploadStatus || "Subiendo archivo..."}</span>
            </div>
          )}
        </div>
      </div>

      {/* Lista compartida */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
          <Clock className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <h2>Elementos compartidos ({items.length})</h2>
        </div>

        {error ? (
          <ErrorState message={error} onRetry={() => loadItems()} />
        ) : loading && items.length === 0 ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="hl-surface rounded-2xl h-36 animate-pulse" />
            <div className="hl-surface rounded-2xl h-36 animate-pulse" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={Share2}
            title="Sin elementos compartidos"
            description="Pegá un texto o subí un archivo arriba para tenerlo disponible al instante en otro dispositivo."
          />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {items.map((it) => (
              <article
                key={it.id}
                className="hl-surface-interactive rounded-2xl p-4 flex flex-col justify-between gap-3 min-w-0"
              >
                <div className="flex items-start justify-between gap-2 min-w-0">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div className="w-9 h-9 rounded-xl bg-[var(--accent-soft-bg)] border border-[var(--accent-soft-border)] text-[var(--accent-primary)] flex items-center justify-center shrink-0">
                      {it.content_type === "file" ? (
                        <File className="w-4 h-4" aria-hidden="true" />
                      ) : (
                        <FileText className="w-4 h-4" aria-hidden="true" />
                      )}
                    </div>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-[var(--text-primary)] truncate">
                        {it.title || (it.content_type === "file" ? it.file_name : "Texto compartido")}
                      </div>
                      <div className="text-xs text-[var(--text-muted)] flex flex-wrap items-center gap-1.5 tabular-nums">
                        <span>{it.time_str}</span>
                        <span>·</span>
                        <span>{it.sender_device}</span>
                        {it.content_type === "file" && (
                          <>
                            <span>·</span>
                            <span className="text-[var(--accent-soft-text)]">
                              {formatSize(it.file_size)}
                            </span>
                          </>
                        )}
                      </div>
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => handleDelete(it.id)}
                    aria-label={`Eliminar ${it.title || it.file_name || "elemento"}`}
                    className="min-h-[44px] min-w-[44px] sm:min-h-[34px] sm:min-w-[34px] -mr-1.5 -mt-1 flex items-center justify-center rounded-xl text-[var(--text-muted)] hover:text-[var(--status-danger-fg)] hover:bg-[var(--status-danger-bg)] transition-colors cursor-pointer shrink-0"
                  >
                    <Trash2 className="w-4 h-4" aria-hidden="true" />
                  </button>
                </div>

                {it.content_type === "text" ? (
                  <pre className="p-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] font-mono break-words whitespace-pre-wrap max-h-36 overflow-y-auto">
                    {it.text_content}
                  </pre>
                ) : (
                  <div className="p-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] flex items-center justify-between gap-2 text-xs font-mono text-[var(--text-secondary)]">
                    <span className="truncate">{it.file_name}</span>
                    <span className="text-[var(--accent-soft-text)] shrink-0 tabular-nums">
                      {formatSize(it.file_size)}
                    </span>
                  </div>
                )}

                <div className="pt-2.5 border-t border-[var(--border-subtle)] flex justify-end">
                  {it.content_type === "text" ? (
                    <ActionButton
                      variant={copiedId === it.id ? "success" : "secondary"}
                      icon={copiedId === it.id ? Check : Copy}
                      onClick={() => handleCopyText(it.id, it.text_content)}
                    >
                      {copiedId === it.id ? "Copiado" : "Copiar texto"}
                    </ActionButton>
                  ) : (
                    <a
                      href={`/api/v1/dropzone/download?id=${it.id}`}
                      download={it.file_name}
                      className="hl-btn-primary min-h-[44px] sm:min-h-[38px] px-4 py-2 rounded-xl text-sm sm:text-xs inline-flex items-center gap-2 transition-all"
                    >
                      <Download className="w-4 h-4 sm:w-3.5 sm:h-3.5" aria-hidden="true" />
                      <span>Descargar ({formatSize(it.file_size)})</span>
                    </a>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
