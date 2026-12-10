import React, { useState, useEffect, useRef, useCallback } from "react";
import {
  MapPin, RefreshCw, Plus, Check, ShieldCheck, AlertCircle, X, Sliders,
  ArrowUpRight, Send, Trash2, Undo2, FileText, Download, Copy, Printer,
  Edit3, Eye, Save, Building2, Globe, Briefcase, Radar
} from "lucide-react";
import {
  PageHeader, SearchFilterBar, FeedCard, MetricTile, StatusBadge,
  ActionButton, EmptyState, ErrorState, SkeletonGrid, NoticeBanner
} from "./components/ui/index.js";
import { fetchJson, formatApiError } from "./utils/polling.js";

const cleanText = (str) => {
  if (!str || typeof str !== "string") return "";
  return str
    .replace(/Pasant\?as/gi, "Pasantías")
    .replace(/Pasant\?a/gi, "Pasantía")
    .replace(/Ingenier\?a/gi, "Ingeniería")
    .replace(/tecnolog\?a/gi, "tecnología")
    .replace(/electr\?nica/gi, "electrónica")
    .replace(/t\?cnico/gi, "técnico")
    .replace(/atenci\?n/gi, "atención")
    .replace(/gesti\?n/gi, "gestión")
    .replace(/inform\?tica/gi, "informática")
    .replace(/pr\?ctica/gi, "práctica")
    .replace(/compa\?\?a/gi, "compañía")
    .replace(/([a-zA-ZáéíóúÁÉÍÓÚñÑ])\?([a-zA-Z])/g, "$1í$2");
};

const isTopFinding = (f) => (f.is_top || (f.modality || "").startsWith("TOP") ? 1 : 0);

const EMPTY_STATS = {
  total_scraped: 0,
  unread_count: 0,
  applied_count: 0,
  rejected_count: 0,
  pending_count: 0,
  active_targets_count: 0,
};

let _radarCache = null;

export default function AgentRadar() {
  const [findings, setFindings] = useState(() => _radarCache?.findings || []);
  const [targets, setTargets] = useState(() => _radarCache?.targets || []);
  const [stats, setStats] = useState(() => _radarCache?.stats || EMPTY_STATS);
  const [loading, setLoading] = useState(() => !_radarCache);
  const [error, setError] = useState(null);
  const [reloadTick, setReloadTick] = useState(0);

  const [scanning, setScanning] = useState(false);
  const [notice, setNotice] = useState(null);
  const [filter, setFilter] = useState("new"); // "new" | "top" | "applied"
  const [appliedTopOnly, setAppliedTopOnly] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [showTargetsModal, setShowTargetsModal] = useState(false);
  const [topMonitor, setTopMonitor] = useState({ total: 0, last_scan: 0, scanning: false });

  // Descarte reversible con ventana de 5s antes de enviar /archive
  const [pendingDiscard, setPendingDiscard] = useState(null); // { item, timerId }
  const pendingDiscardRef = useRef(null);

  // Verificador
  const [verifying, setVerifying] = useState(false);
  const [verifyMsg, setVerifyMsg] = useState("");

  // Modal de documentos (CV / Cover Letter)
  const [docModal, setDocModal] = useState({
    isOpen: false,
    finding: null,
    docType: "cv",
    language: "auto",
    loading: false,
    error: null,
    docData: null,
  });
  const [isEditingDoc, setIsEditingDoc] = useState(false);
  const [editableHtml, setEditableHtml] = useState("");
  const [savingDoc, setSavingDoc] = useState(false);
  const [docFeedback, setDocFeedback] = useState(null);
  const [copiedText, setCopiedText] = useState(false);
  const iframeRef = useRef(null);

  // Form nuevo portal
  const [newTargetName, setNewTargetName] = useState("");
  const [newTargetUrl, setNewTargetUrl] = useState("");
  const [newTargetCriteria, setNewTargetCriteria] = useState("");
  const [isAddingTarget, setIsAddingTarget] = useState(false);

  // Refs de intervalos para cleanup seguro al desmontar
  const scanPollRef = useRef(null);
  const topPollRef = useRef(null);
  const verifyPollRef = useRef(null);
  const aliveRef = useRef(true);

  const clearPoll = (ref) => {
    if (ref.current) {
      clearInterval(ref.current);
      ref.current = null;
    }
  };

  const commitArchive = useCallback(async (id) => {
    try {
      await fetchJson("/api/v1/agent/archive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
    } catch {
      // Silencioso al desmontar; en vivo se maneja en la accion
    }
  }, []);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      clearPoll(scanPollRef);
      clearPoll(topPollRef);
      clearPoll(verifyPollRef);
      if (pendingDiscardRef.current) {
        clearTimeout(pendingDiscardRef.current.timerId);
        commitArchive(pendingDiscardRef.current.item.id);
        pendingDiscardRef.current = null;
      }
    };
  }, [commitArchive]);

  // Escape cierra modales
  useEffect(() => {
    if (!showTargetsModal && !docModal.isOpen) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") {
        if (docModal.isOpen) setDocModal((prev) => ({ ...prev, isOpen: false }));
        else if (showTargetsModal) setShowTargetsModal(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [showTargetsModal, docModal.isOpen]);

  // Carga inicial + recargas controladas con AbortController
  useEffect(() => {
    const ctrl = new AbortController();

    const load = async () => {
      try {
        const [resFindings, resTargets] = await Promise.all([
          fetchJson("/api/v1/agent/findings?limit=300", { signal: ctrl.signal }),
          fetchJson("/api/v1/agent/targets", { signal: ctrl.signal }),
        ]);

        if (!resFindings.ok) {
          throw new Error(formatApiError(resFindings.status, resFindings.data));
        }

        const fData = resFindings.data || {};
        const list = Array.isArray(fData.findings) ? fData.findings : [];
        const tList = resTargets.ok && Array.isArray(resTargets.data?.targets)
          ? resTargets.data.targets
          : [];

        setFindings(list);
        setTargets(tList);

        let nextStats;
        if (fData.stats) {
          nextStats = {
            ...fData.stats,
            active_targets_count: tList.filter((t) => t.active).length,
          };
        } else {
          const applied = list.filter((f) => f.is_applied).length;
          const rejected = list.filter((f) => f.is_applied && f.is_rejected).length;
          nextStats = {
            total_scraped: fData.total_count ?? list.length,
            unread_count: fData.unread_count ?? list.filter((f) => !f.is_read).length,
            applied_count: applied,
            rejected_count: rejected,
            pending_count: Math.max(0, applied - rejected),
            active_targets_count: tList.filter((t) => t.active).length,
          };
        }
        setStats(nextStats);
        _radarCache = { findings: list, targets: tList, stats: nextStats };
        setError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setError(err.message || "No se pudo conectar con Radar IT.");
      } finally {
        if (!ctrl.signal.aborted) setLoading(false);
      }
    };

    load();
    return () => ctrl.abort();
  }, [reloadTick]);

  const triggerReload = () => setReloadTick((v) => v + 1);

  const fetchTopMonitor = useCallback(async (signal) => {
    try {
      const res = await fetchJson("/api/v1/agent/top-companies", { signal });
      if (res.ok && res.data && aliveRef.current) {
        setTopMonitor({
          total: (res.data.companies || []).length,
          last_scan: res.data.last_scan || 0,
          scanning: Boolean(res.data.scanning),
        });
        return Boolean(res.data.scanning);
      }
    } catch {
      return false;
    }
    return false;
  }, []);

  useEffect(() => {
    if (filter !== "top") return undefined;
    const ctrl = new AbortController();
    fetchJson("/api/v1/agent/top-companies", { signal: ctrl.signal })
      .then((res) => {
        if (res.ok && res.data && aliveRef.current) {
          setTopMonitor({
            total: (res.data.companies || []).length,
            last_scan: res.data.last_scan || 0,
            scanning: Boolean(res.data.scanning),
          });
        }
      })
      .catch(() => {});
    return () => ctrl.abort();
  }, [filter]);

  const handleTopScan = async () => {
    setTopMonitor((prev) => ({ ...prev, scanning: true }));
    try {
      await fetchJson("/api/v1/agent/top-companies/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
    } catch {
      // Sigue chequeo de estado
    }
    clearPoll(topPollRef);
    topPollRef.current = setInterval(async () => {
      const still = await fetchTopMonitor();
      if (!still) {
        clearPoll(topPollRef);
        triggerReload();
      }
    }, 15000);
  };

  const handleRunScan = async (targetId = null) => {
    if (scanning) return;
    setScanning(true);
    setNotice(null);
    try {
      const res = await fetchJson("/api/v1/agent/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(targetId ? { target_id: targetId, force: true } : { force: true }),
      });

      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      const data = res.data || {};

      if (data.status === "started" || data.scanning) {
        let attempts = 0;
        const maxAttempts = 40;
        clearPoll(scanPollRef);
        scanPollRef.current = setInterval(async () => {
          attempts += 1;
          try {
            const stRes = await fetchJson("/api/v1/agent/status");
            if (stRes.ok && stRes.data && (!stRes.data.scanning || attempts >= maxAttempts)) {
              clearPoll(scanPollRef);
              if (!aliveRef.current) return;
              setScanning(false);
              const lr = stRes.data.last_result;
              setNotice({
                tone: lr?.status === "error" ? "danger" : "success",
                text:
                  lr?.status === "error"
                    ? `Error en el rastreo: ${lr.message || "fallo de conexión"}`
                    : `Rastreo completado: ${lr?.new_findings ?? 0} ofertas nuevas.`,
              });
              triggerReload();
            }
          } catch {
            // Reintenta en el proximo tick
          }
        }, 2500);
      } else {
        setScanning(false);
        setNotice({
          tone: data.status === "error" ? "danger" : "success",
          text:
            data.status === "error"
              ? `Error en el rastreo: ${data.message || "fallo de conexión"}`
              : `Rastreo completado: ${data.new_findings ?? 0} ofertas nuevas.`,
        });
        triggerReload();
      }
    } catch (err) {
      setNotice({ tone: "danger", text: `No se pudo iniciar el rastreo: ${err.message}` });
      setScanning(false);
    }
  };

  const handleApply = async (id) => {
    const res = await fetchJson("/api/v1/agent/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (res.ok) {
      setFindings((prev) =>
        prev.map((f) => (f.id === id ? { ...f, is_applied: true, is_read: true, is_rejected: false } : f))
      );
      setStats((prev) => ({
        ...prev,
        applied_count: prev.applied_count + 1,
        pending_count: prev.pending_count + 1,
        unread_count: Math.max(0, prev.unread_count - 1),
      }));
    } else {
      setNotice({ tone: "danger", text: `No se pudo marcar como postulada: ${formatApiError(res.status, res.data)}` });
    }
  };

  const handleUnapply = async (id) => {
    const item = findings.find((f) => f.id === id);
    const wasRejected = item?.is_rejected;
    const res = await fetchJson("/api/v1/agent/unapply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (res.ok) {
      setFindings((prev) =>
        prev.map((f) => (f.id === id ? { ...f, is_applied: false, is_rejected: false } : f))
      );
      setStats((prev) => ({
        ...prev,
        applied_count: Math.max(0, prev.applied_count - 1),
        rejected_count: wasRejected ? Math.max(0, prev.rejected_count - 1) : prev.rejected_count,
        pending_count: wasRejected ? prev.pending_count : Math.max(0, prev.pending_count - 1),
      }));
    } else {
      setNotice({ tone: "danger", text: `No se pudo quitar la postulación: ${formatApiError(res.status, res.data)}` });
    }
  };

  const handleReject = async (id) => {
    const res = await fetchJson("/api/v1/agent/reject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (res.ok) {
      setFindings((prev) =>
        prev.map((f) => (f.id === id ? { ...f, is_rejected: true, is_applied: true, is_read: true } : f))
      );
      setStats((prev) => ({
        ...prev,
        rejected_count: prev.rejected_count + 1,
        pending_count: Math.max(0, prev.pending_count - 1),
      }));
    }
  };

  const handleUnreject = async (id) => {
    const res = await fetchJson("/api/v1/agent/unreject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (res.ok) {
      setFindings((prev) => prev.map((f) => (f.id === id ? { ...f, is_rejected: false } : f)));
      setStats((prev) => ({
        ...prev,
        rejected_count: Math.max(0, prev.rejected_count - 1),
        pending_count: prev.pending_count + 1,
      }));
    }
  };

  // Descarte reversible con 5s para deshacer antes de archivar definitivamente en backend
  const handleDiscard = (item) => {
    if (pendingDiscardRef.current) {
      clearTimeout(pendingDiscardRef.current.timerId);
      commitArchive(pendingDiscardRef.current.item.id);
      pendingDiscardRef.current = null;
    }

    setFindings((prev) => prev.filter((f) => f.id !== item.id));
    setStats((prev) => ({
      ...prev,
      total_scraped: Math.max(0, prev.total_scraped - 1),
      unread_count: !item.is_read ? Math.max(0, prev.unread_count - 1) : prev.unread_count,
      applied_count: item.is_applied ? Math.max(0, prev.applied_count - 1) : prev.applied_count,
      rejected_count: item.is_applied && item.is_rejected ? Math.max(0, prev.rejected_count - 1) : prev.rejected_count,
      pending_count: item.is_applied && !item.is_rejected ? Math.max(0, prev.pending_count - 1) : prev.pending_count,
    }));

    const timerId = setTimeout(async () => {
      pendingDiscardRef.current = null;
      if (aliveRef.current) setPendingDiscard(null);
      await commitArchive(item.id);
    }, 5500);

    const entry = { item, timerId };
    pendingDiscardRef.current = entry;
    setPendingDiscard(entry);
  };

  const handleUndoDiscard = () => {
    const entry = pendingDiscardRef.current;
    if (!entry) return;
    clearTimeout(entry.timerId);
    pendingDiscardRef.current = null;
    setPendingDiscard(null);
    const { item } = entry;
    setFindings((prev) => [item, ...prev.filter((f) => f.id !== item.id)]);
    setStats((prev) => ({
      ...prev,
      total_scraped: prev.total_scraped + 1,
      unread_count: !item.is_read ? prev.unread_count + 1 : prev.unread_count,
      applied_count: item.is_applied ? prev.applied_count + 1 : prev.applied_count,
      rejected_count: item.is_applied && item.is_rejected ? prev.rejected_count + 1 : prev.rejected_count,
      pending_count: item.is_applied && !item.is_rejected ? prev.pending_count + 1 : prev.pending_count,
    }));
  };

  const handleToggleTarget = async (id) => {
    const res = await fetchJson("/api/v1/agent/targets/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (res.ok) {
      setTargets((prev) => {
        const next = prev.map((t) => (t.id === id ? { ...t, active: !t.active } : t));
        setStats((s) => ({ ...s, active_targets_count: next.filter((t) => t.active).length }));
        return next;
      });
    }
  };

  const handleAddTarget = async (e) => {
    e.preventDefault();
    if (!newTargetName.trim() || !newTargetUrl.trim()) return;
    setIsAddingTarget(true);
    try {
      const res = await fetchJson("/api/v1/agent/targets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: newTargetName.trim(),
          url: newTargetUrl.trim(),
          category: "Bolsa Universitaria / IT",
          criteria:
            newTargetCriteria.trim() ||
            "Pasantías y empleos part-time en CABA o remoto para estudiante de ingeniería informática.",
          interval_hours: 6,
        }),
      });
      if (res.ok) {
        setNewTargetName("");
        setNewTargetUrl("");
        setNewTargetCriteria("");
        triggerReload();
      }
    } finally {
      setIsAddingTarget(false);
    }
  };

  const triggerDocGeneration = async (findingId, docType, language) => {
    setDocModal((prev) => ({ ...prev, loading: true, error: null }));
    try {
      const res = await fetchJson("/api/v1/agent/generate-doc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          finding_id: findingId,
          doc_type: docType,
          language,
        }),
      });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      if (res.data?.status !== "ok") throw new Error(res.data?.message || "Error al generar documento");
      setDocModal((prev) => ({ ...prev, loading: false, docData: res.data }));
      triggerReload();
    } catch (err) {
      setDocModal((prev) => ({ ...prev, loading: false, error: err.message }));
    }
  };

  const handleOpenDocModal = async (finding, docType = "cv") => {
    const lang = finding.language || "auto";
    setIsEditingDoc(false);
    setDocModal({
      isOpen: true,
      finding,
      docType,
      language: lang,
      loading: true,
      error: null,
      docData: null,
    });

    try {
      const res = await fetchJson(`/api/v1/agent/doc?id=${finding.id}&type=${docType}`);
      if (res.ok && res.data?.html) {
        setDocModal((prev) => ({ ...prev, loading: false, docData: res.data }));
        return;
      }
      await triggerDocGeneration(finding.id, docType, lang);
    } catch (err) {
      setDocModal((prev) => ({ ...prev, loading: false, error: err.message }));
    }
  };

  const handleToggleEdit = () => {
    if (!isEditingDoc) {
      setEditableHtml(docModal.docData?.html || "");
      setIsEditingDoc(true);
    } else {
      setIsEditingDoc(false);
    }
  };

  const handleSaveEditedDoc = async () => {
    if (!docModal.finding?.id || !editableHtml) return;
    setSavingDoc(true);
    setDocFeedback("Guardando cambios...");
    try {
      const res = await fetchJson("/api/v1/agent/save-doc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          finding_id: docModal.finding.id,
          doc_type: docModal.docType,
          html: editableHtml,
        }),
      });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setDocModal((prev) => ({
        ...prev,
        docData: {
          ...prev.docData,
          html: editableHtml,
          has_pdf: res.data?.has_pdf,
          pdf_base64: res.data?.pdf_base64,
        },
      }));
      setIsEditingDoc(false);
      setDocFeedback("Documento guardado.");
      triggerReload();
    } catch (err) {
      setDocFeedback(`Error al guardar: ${err.message}`);
    } finally {
      setSavingDoc(false);
      setTimeout(() => {
        if (aliveRef.current) setDocFeedback(null);
      }, 3000);
    }
  };

  const handleDownloadPdf = (findingId, docType) => {
    window.open(`/api/v1/agent/download-doc?id=${findingId}&type=${docType}`, "_blank");
  };

  const handlePrintDoc = () => {
    if (iframeRef.current?.contentWindow) {
      iframeRef.current.contentWindow.print();
    }
  };

  const handleCopyText = async () => {
    if (!docModal.docData?.html) return;
    const tmp = document.createElement("div");
    tmp.innerHTML = docModal.docData.html;
    const txt = tmp.innerText || tmp.textContent || "";
    try {
      await navigator.clipboard.writeText(txt);
      setCopiedText(true);
      setTimeout(() => setCopiedText(false), 1800);
    } catch {
      setDocFeedback("No se pudo copiar el texto.");
    }
  };

  const handleVerifyOffers = async () => {
    if (verifying) return;
    setVerifying(true);
    setVerifyMsg("");
    try {
      const res = await fetchJson("/api/v1/agent/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (!res.ok || res.data?.status === "error") {
        setVerifyMsg(res.data?.message || "No se pudo iniciar la verificación.");
        setVerifying(false);
        return;
      }
      setVerifyMsg("Verificando avisos abiertos...");
      clearPoll(verifyPollRef);
      verifyPollRef.current = setInterval(async () => {
        try {
          const r2 = await fetchJson("/api/v1/agent/findings?limit=300");
          if (r2.ok && r2.data?.verifier && !r2.data.verifier.running) {
            clearPoll(verifyPollRef);
            if (!aliveRef.current) return;
            setVerifying(false);
            setVerifyMsg(
              `Verificación completa: ${r2.data.verifier.checked} revisadas, ${r2.data.verifier.archived} archivadas.`
            );
            triggerReload();
          }
        } catch {
          // Reintenta en el siguiente ciclo
        }
      }, 20000);
    } catch {
      setVerifyMsg("No se pudo iniciar la verificación.");
      setVerifying(false);
    }
  };

  const filteredFindings = findings.filter((f) => {
    const top = isTopFinding(f);
    if (filter === "new" && (f.is_applied || top)) return false;
    if (filter === "top" && (f.is_applied || !top)) return false;
    if (filter === "applied" && (!f.is_applied || (appliedTopOnly && !top))) return false;

    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      const combined = `${f.title} ${f.company} ${f.summary} ${f.modality} ${f.location} ${f.target_name}`.toLowerCase();
      if (!combined.includes(q)) return false;
    }
    return true;
  });

  const newCount = findings.filter((f) => !f.is_applied && !isTopFinding(f)).length;
  const topCount = findings.filter((f) => !f.is_applied && isTopFinding(f)).length;

  return (
    <div className="space-y-5">
      <PageHeader
        icon={Radar}
        title="Radar IT y Pasantías"
        subtitle="Part-time y pasantías en CABA y remoto"
        meta={`${stats.active_targets_count || targets.filter((t) => t.active).length} portales activos`}
        actions={
          <>
            <ActionButton
              variant="primary"
              icon={RefreshCw}
              loading={scanning}
              onClick={() => handleRunScan()}
            >
              {scanning ? "Rastreando..." : "Rastrear ahora"}
            </ActionButton>
            <ActionButton
              variant="ghost"
              icon={Sliders}
              onClick={() => setShowTargetsModal(true)}
            >
              Portales ({targets.length})
            </ActionButton>
          </>
        }
      />

      {notice && (
        <NoticeBanner tone={notice.tone} onClose={() => setNotice(null)}>
          {notice.text}
        </NoticeBanner>
      )}

      {pendingDiscard && (
        <NoticeBanner tone="warning">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span>
              Oferta &ldquo;{cleanText(pendingDiscard.item.title)}&rdquo; archivada.
            </span>
            <ActionButton
              variant="ghost"
              icon={Undo2}
              onClick={handleUndoDiscard}
              className="!min-h-[34px] !py-1"
            >
              Deshacer
            </ActionButton>
          </div>
        </NoticeBanner>
      )}

      {/* Resumen compacto de 4 KPIs reales */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <MetricTile label="Sin leer" value={stats.unread_count} tone="accent" icon={Radar} iconTone="cyan" />
        <MetricTile label="Postulaciones" value={stats.applied_count} tone="success" icon={Send} iconTone="emerald" />
        <MetricTile label="En espera" value={stats.pending_count} icon={Briefcase} iconTone="sky" />
        <MetricTile
          label="Rechazadas"
          value={stats.rejected_count}
          tone={stats.rejected_count > 0 ? "danger" : "default"}
          icon={AlertCircle}
          iconTone="rose"
        />
      </div>

      {/* Barra unificada de pestanas, busqueda y filtros */}
      <SearchFilterBar
        tabs={[
          { id: "new", label: "Nuevas", count: newCount },
          { id: "top", label: "Empresas Top", count: topCount },
          { id: "applied", label: "Postulaciones", count: stats.applied_count },
        ]}
        activeTab={filter}
        onTabChange={setFilter}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        searchPlaceholder="Buscar puesto, empresa o portal..."
        extraControls={
          <>
            {filter === "applied" && (
              <ActionButton
                variant={appliedTopOnly ? "secondary" : "ghost"}
                onClick={() => setAppliedTopOnly((v) => !v)}
              >
                Solo empresas top
              </ActionButton>
            )}
            {filter === "top" && (
              <ActionButton
                variant="ghost"
                icon={RefreshCw}
                loading={topMonitor.scanning}
                onClick={handleTopScan}
              >
                {topMonitor.scanning ? "Revisando..." : "Revisar empresas"}
              </ActionButton>
            )}
            <ActionButton
              variant="ghost"
              icon={ShieldCheck}
              loading={verifying}
              onClick={handleVerifyOffers}
              title="Revisa cada aviso abierto y archiva los cerrados o fuera de perfil"
            >
              {verifying ? "Verificando..." : "Verificar ofertas"}
            </ActionButton>
          </>
        }
      />

      {verifyMsg && (
        <NoticeBanner tone="info" onClose={() => setVerifyMsg("")}>
          {verifyMsg}
        </NoticeBanner>
      )}

      {/* Listado unificado con FeedCard */}
      {loading ? (
        <SkeletonGrid count={4} />
      ) : error ? (
        <ErrorState
          title="No se pudieron cargar las pasantías"
          message={error}
          onRetry={triggerReload}
        />
      ) : filteredFindings.length === 0 ? (
        <EmptyState
          icon={Briefcase}
          title={
            searchQuery
              ? `Sin resultados para "${searchQuery}"`
              : filter === "applied"
              ? appliedTopOnly
                ? "Sin postulaciones en empresas top"
                : "Todavía no registraste postulaciones"
              : filter === "top"
              ? "Sin ofertas nuevas de empresas top"
              : "No hay ofertas nuevas"
          }
          description={
            searchQuery
              ? "Probá con otro término o limpiá el filtro de búsqueda."
              : "Podés ejecutar un rastreo manual para consultar los portales activos."
          }
          actionLabel={searchQuery ? "Limpiar búsqueda" : "Rastrear ahora"}
          onAction={searchQuery ? () => setSearchQuery("") : () => handleRunScan()}
        />
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {filteredFindings.map((finding) => {
            const metaRows = [
              {
                icon: Building2,
                text: cleanText(finding.company) || "Empresa sin informar",
                emphasis: true,
              },
              ...(finding.location
                ? [{ icon: MapPin, text: cleanText(finding.location) }]
                : []),
              ...(finding.target_name
                ? [{ icon: Globe, text: cleanText(finding.target_name) }]
                : []),
            ];

            return (
              <FeedCard
                key={finding.id}
                timestamp={finding.date_str}
                title={cleanText(finding.title)}
                summary={cleanText(finding.summary)}
                metaRows={metaRows}
                badges={
                  <>
                    <StatusBadge tone="neutral">{cleanText(finding.modality)}</StatusBadge>
                    {finding.is_applied && (
                      <StatusBadge tone={finding.is_rejected ? "danger" : "success"}>
                        {finding.is_rejected ? "Rechazada" : "En espera"}
                      </StatusBadge>
                    )}
                    {finding.verify_status === "ok" ? (
                      <StatusBadge
                        tone="info"
                        icon={ShieldCheck}
                        title={finding.verify_reason || "Aviso verificado"}
                      >
                        Verificada
                      </StatusBadge>
                    ) : finding.verify_status && finding.verify_status !== "sin_leer" ? (
                      <StatusBadge
                        tone="warning"
                        icon={AlertCircle}
                        title={finding.verify_reason}
                      >
                        {finding.verify_label}
                      </StatusBadge>
                    ) : null}
                  </>
                }
                linksSlot={
                  <>
                    <a
                      href={finding.link}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="hl-btn-ghost min-h-[44px] sm:min-h-[38px] px-3.5 rounded-xl text-xs inline-flex items-center gap-1.5 transition-all"
                    >
                      <span>Ver oferta</span>
                      <ArrowUpRight className="w-3.5 h-3.5 text-cyan-300" aria-hidden="true" />
                    </a>
                    <ActionButton
                      variant="ghost"
                      icon={FileText}
                      onClick={() => handleOpenDocModal(finding, "cv")}
                      title="CV personalizado"
                    >
                      {finding.has_cv_pdf ? "Ver CV" : "CV"}
                    </ActionButton>
                    <ActionButton
                      variant="ghost"
                      icon={Edit3}
                      onClick={() => handleOpenDocModal(finding, "cover_letter")}
                      title="Carta de presentación personalizada"
                    >
                      {finding.has_cover_letter_pdf ? "Ver carta" : "Carta"}
                    </ActionButton>
                  </>
                }
                actionsSlot={
                  <>
                    <div className="flex flex-wrap items-center gap-2">
                      {finding.is_applied ? (
                        <>
                          <ActionButton
                            variant="ghost"
                            onClick={() =>
                              finding.is_rejected
                                ? handleUnreject(finding.id)
                                : handleReject(finding.id)
                            }
                          >
                            {finding.is_rejected ? "Volver a espera" : "Me rechazaron"}
                          </ActionButton>
                          <ActionButton
                            variant="ghost"
                            size="icon"
                            icon={Undo2}
                            aria-label="Quitar de mis postulaciones"
                            title="Quitar de mis postulaciones"
                            onClick={() => handleUnapply(finding.id)}
                          />
                        </>
                      ) : (
                        <ActionButton
                          variant="secondary"
                          icon={Send}
                          onClick={() => handleApply(finding.id)}
                        >
                          Postularse
                        </ActionButton>
                      )}
                    </div>

                    <ActionButton
                      variant="danger"
                      size="icon"
                      icon={Trash2}
                      aria-label={`Descartar oferta ${cleanText(finding.title)}`}
                      title="Descartar oferta"
                      onClick={() => handleDiscard(finding)}
                    />
                  </>
                }
              />
            );
          })}
        </div>
      )}

      {/* Modal de Documentos (CV / Cover Letter) — sin amber ni purple */}
      {docModal.isOpen && docModal.finding && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Documento personalizado"
          className="fixed inset-0 bg-[var(--bg-scrim)] backdrop-blur-sm z-50 flex items-center justify-center p-3 sm:p-6"
          onClick={() => setDocModal((prev) => ({ ...prev, isOpen: false }))}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="hl-glass-overlay rounded-2xl p-4 sm:p-6 max-w-4xl w-full max-h-[92vh] flex flex-col gap-4"
          >
            <div className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge tone="info">
                    {docModal.docType === "cv" ? "CV Harvard ATS" : "Cover Letter"}
                  </StatusBadge>
                  {docModal.docData?.model_used && (
                    <span className="text-xs text-[var(--text-muted)] font-mono">
                      {docModal.docData.model_used}
                    </span>
                  )}
                </div>
                <h2 className="text-base font-semibold text-[var(--text-primary)] truncate">
                  {cleanText(docModal.finding.title)} ·{" "}
                  <span className="text-[var(--accent-soft-text)]">
                    {cleanText(docModal.finding.company)}
                  </span>
                </h2>
              </div>

              <button
                type="button"
                onClick={() => setDocModal((prev) => ({ ...prev, isOpen: false }))}
                aria-label="Cerrar modal de documento"
                className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] flex items-center justify-center rounded-xl text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-elevated)] cursor-pointer shrink-0"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1 p-1 rounded-xl bg-[var(--bg-surface)] border border-[var(--border-subtle)]">
                <button
                  type="button"
                  onClick={() => handleOpenDocModal(docModal.finding, "cv")}
                  className={`min-h-[38px] px-3 rounded-lg text-xs font-medium cursor-pointer border transition-colors ${
                    docModal.docType === "cv"
                      ? "bg-[var(--accent-soft-bg)] text-[var(--accent-soft-text)] border-[var(--accent-soft-border)]"
                      : "text-[var(--text-secondary)] border-transparent hover:text-[var(--text-primary)]"
                  }`}
                >
                  CV Harvard
                </button>
                <button
                  type="button"
                  onClick={() => handleOpenDocModal(docModal.finding, "cover_letter")}
                  className={`min-h-[38px] px-3 rounded-lg text-xs font-medium cursor-pointer border transition-colors ${
                    docModal.docType === "cover_letter"
                      ? "bg-[var(--accent-soft-bg)] text-[var(--accent-soft-text)] border-[var(--accent-soft-border)]"
                      : "text-[var(--text-secondary)] border-transparent hover:text-[var(--text-primary)]"
                  }`}
                >
                  Cover Letter
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                <ActionButton
                  variant={docModal.docData?.language === "es" ? "secondary" : "ghost"}
                  onClick={() => triggerDocGeneration(docModal.finding.id, docModal.docType, "es")}
                >
                  Español
                </ActionButton>
                <ActionButton
                  variant={docModal.docData?.language === "en" ? "secondary" : "ghost"}
                  onClick={() => triggerDocGeneration(docModal.finding.id, docModal.docType, "en")}
                >
                  English
                </ActionButton>
                <ActionButton
                  variant={isEditingDoc ? "secondary" : "ghost"}
                  icon={isEditingDoc ? Eye : Edit3}
                  disabled={!docModal.docData?.html}
                  onClick={handleToggleEdit}
                >
                  {isEditingDoc ? "Vista previa" : "Editar"}
                </ActionButton>
                {isEditingDoc && (
                  <ActionButton
                    variant="primary"
                    icon={Save}
                    loading={savingDoc}
                    onClick={handleSaveEditedDoc}
                  >
                    Guardar
                  </ActionButton>
                )}
                {docModal.docData?.has_pdf && !isEditingDoc && (
                  <ActionButton
                    variant="primary"
                    icon={Download}
                    onClick={() => handleDownloadPdf(docModal.finding.id, docModal.docType)}
                  >
                    PDF
                  </ActionButton>
                )}
                <ActionButton
                  variant="ghost"
                  icon={copiedText ? Check : Copy}
                  disabled={!docModal.docData?.html}
                  onClick={handleCopyText}
                >
                  {copiedText ? "Copiado" : "Copiar"}
                </ActionButton>
                <ActionButton
                  variant="ghost"
                  size="icon"
                  icon={Printer}
                  disabled={!docModal.docData?.html}
                  aria-label="Imprimir documento"
                  onClick={handlePrintDoc}
                />
                <ActionButton
                  variant="ghost"
                  size="icon"
                  icon={RefreshCw}
                  loading={docModal.loading}
                  aria-label="Regenerar documento"
                  onClick={() =>
                    triggerDocGeneration(docModal.finding.id, docModal.docType, docModal.language)
                  }
                />
              </div>
            </div>

            {docFeedback && <NoticeBanner tone="info">{docFeedback}</NoticeBanner>}

            <div className="flex-1 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] flex flex-col items-center justify-center min-h-[380px]">
              {docModal.loading ? (
                <div className="text-center space-y-2 p-6">
                  <RefreshCw className="w-6 h-6 text-[var(--accent-primary)] animate-spin mx-auto" aria-hidden="true" />
                  <div className="text-sm font-medium text-[var(--text-primary)]">
                    Generando {docModal.docType === "cv" ? "CV" : "carta"}...
                  </div>
                </div>
              ) : docModal.error ? (
                <ErrorState
                  title="Error al generar documento"
                  message={docModal.error}
                  onRetry={() =>
                    triggerDocGeneration(docModal.finding.id, docModal.docType, docModal.language)
                  }
                />
              ) : isEditingDoc ? (
                <div className="w-full h-full p-3 flex flex-col gap-2">
                  <span className="text-xs text-[var(--status-warning-fg)]">
                    Modo edición HTML. Guardar actualiza el documento en el servidor.
                  </span>
                  <textarea
                    value={editableHtml}
                    onChange={(e) => setEditableHtml(e.target.value)}
                    rows={16}
                    className="w-full flex-1 p-3 rounded-xl bg-[var(--bg-surface)] border border-[var(--border-default)] text-sm font-mono text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none resize-none"
                  />
                </div>
              ) : docModal.docData?.html ? (
                <iframe
                  ref={iframeRef}
                  srcDoc={docModal.docData.html}
                  className="w-full h-full min-h-[420px] max-h-[60vh] rounded-xl bg-white"
                  title="Vista previa del documento"
                />
              ) : null}
            </div>
          </div>
        </div>
      )}

      {/* Modal de Portales / Targets */}
      {showTargetsModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Portales de empleo"
          className="fixed inset-0 bg-[var(--bg-scrim)] backdrop-blur-sm z-50 flex items-center justify-center p-3 sm:p-6"
          onClick={() => setShowTargetsModal(false)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="hl-glass-overlay rounded-2xl p-5 sm:p-6 max-w-2xl w-full max-h-[90vh] overflow-y-auto space-y-5"
          >
            <div className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
              <div>
                <h2 className="text-base font-semibold text-[var(--text-primary)]">
                  Portales de empleo ({targets.length})
                </h2>
                <p className="text-xs text-[var(--text-secondary)]">
                  Fuentes rastreadas por el agente de pasantías
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowTargetsModal(false)}
                aria-label="Cerrar portales"
                className="min-h-[44px] min-w-[44px] sm:min-h-[36px] sm:min-w-[36px] flex items-center justify-center rounded-xl text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-elevated)] cursor-pointer"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>

            <div className="space-y-3">
              {targets.map((t) => (
                <div
                  key={t.id}
                  className="hl-surface rounded-xl p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 min-w-0"
                >
                  <div className="space-y-1 min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm text-[var(--text-primary)] truncate">
                        {cleanText(t.name)}
                      </span>
                      <StatusBadge tone={t.active ? "success" : "neutral"}>
                        {t.active ? "Activo" : "Pausado"}
                      </StatusBadge>
                    </div>
                    <div className="text-xs font-mono text-[var(--text-muted)] truncate" title={t.url}>
                      {t.url}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)] line-clamp-2">
                      {cleanText(t.criteria)}
                    </div>
                    {t.last_checked_str && (
                      <div className="text-xs text-[var(--accent-soft-text)] tabular-nums">
                        Último escaneo: {t.last_checked_str}
                      </div>
                    )}
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    <ActionButton
                      variant="secondary"
                      disabled={scanning}
                      onClick={() => handleRunScan(t.id)}
                    >
                      Escanear
                    </ActionButton>
                    <ActionButton
                      variant={t.active ? "ghost" : "success"}
                      onClick={() => handleToggleTarget(t.id)}
                    >
                      {t.active ? "Pausar" : "Activar"}
                    </ActionButton>
                  </div>
                </div>
              ))}
            </div>

            <form
              onSubmit={handleAddTarget}
              className="hl-surface rounded-xl p-4 space-y-3"
            >
              <div className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
                <Plus className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>Agregar portal</span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <input
                  type="text"
                  placeholder="Nombre del portal"
                  value={newTargetName}
                  onChange={(e) => setNewTargetName(e.target.value)}
                  className="w-full min-h-[44px] px-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                  required
                />
                <input
                  type="url"
                  placeholder="https://..."
                  value={newTargetUrl}
                  onChange={(e) => setNewTargetUrl(e.target.value)}
                  className="w-full min-h-[44px] px-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                  required
                />
              </div>

              <textarea
                placeholder="Criterios de búsqueda (opcional)"
                value={newTargetCriteria}
                onChange={(e) => setNewTargetCriteria(e.target.value)}
                rows={2}
                className="w-full p-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
              />

              <div className="flex justify-end">
                <ActionButton
                  type="submit"
                  variant="primary"
                  icon={Plus}
                  loading={isAddingTarget}
                >
                  {isAddingTarget ? "Guardando..." : "Guardar portal"}
                </ActionButton>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
