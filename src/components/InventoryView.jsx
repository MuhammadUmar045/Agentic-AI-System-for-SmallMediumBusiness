import React, { useState, useRef, useEffect, useCallback } from "react";
import {
  UploadCloud, FileDown, TrendingUp, TrendingDown, MinusCircle, AlertTriangle,
  Sparkles, Package, Mail, MessageCircle, Truck, Plus, X, Pencil, Trash2, BarChart3
} from "lucide-react";
import { C, INITIAL_INVENTORY } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { invStatus, parseSimpleCsv, mapInventoryCsv, downloadTextFile } from "../utils/helpers.js";
import { agentMapCsv, getAccessToken, inventoryList, inventoryCreate, inventoryUpdate, inventoryDelete, inventoryProfitability } from "../utils/api.js";
import { Card, Btn, Badge } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";
import DomainAgentDrawer from "./DomainAgentDrawer.jsx";
import ReorderSupplierModal from "./ReorderSupplierModal.jsx";

export default function InventoryView({ showToast, role }) {
  const { state, dispatch } = useAppState();
  const items = state.inventory;
  const suppliers = state.suppliers || [];
  const effectiveRole = role || state.role;
  const canViewProfit = effectiveRole === "owner" || effectiveRole === "manager";
  const lowCount = items.filter((i) => invStatus(i) !== "ok" && !i.reordered).length;
  const fileInputRef = useRef(null);

  const [activeTab, setActiveTab] = useState("stock"); // "stock" | "profitability"
  const [profitReport, setProfitReport] = useState(null);
  const [profitLoading, setProfitLoading] = useState(false);
  const [profitSort, setProfitSort] = useState("total_profit:desc");
  const [profitCategory, setProfitCategory] = useState("all");

  const [agentOpen, setAgentOpen] = useState(false);
  const [selectedReorderItem, setSelectedReorderItem] = useState(null);
  const [agentInitialPrompt, setAgentInitialPrompt] = useState("");
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [editingItem, setEditingItem] = useState(null);
  const [newItemForm, setNewItemForm] = useState({
    name: "",
    sku: "",
    category: "General",
    stock: 50,
    threshold: 20,
    price: 250,
    cost_price: 180,
    supplierName: "",
  });

  const loadProfitability = useCallback(async () => {
    if (!canViewProfit || !getAccessToken()) return;
    const [sort_by, order] = profitSort.split(":");
    setProfitLoading(true);
    try {
      const data = await inventoryProfitability({
        sort_by,
        order,
        category: profitCategory !== "all" ? profitCategory : undefined,
      });
      setProfitReport(data);
    } catch (err) {
      showToast(err.message || "Failed to load profitability report.", "error");
    } finally {
      setProfitLoading(false);
    }
  }, [canViewProfit, profitSort, profitCategory, showToast]);

  useEffect(() => {
    if (!getAccessToken()) return;
    inventoryList()
      .then((rows) => {
        if (Array.isArray(rows)) dispatch({ type: "SET_INVENTORY", items: rows });
      })
      .catch(() => {});
  }, [dispatch]);

  useEffect(() => {
    if (activeTab === "profitability" && canViewProfit) {
      loadProfitability();
    }
  }, [activeTab, canViewProfit, loadProfitability]);

  const openAddProduct = () => {
    setEditingItem(null);
    setNewItemForm({ name: "", sku: "", category: "General", stock: 50, threshold: 20, price: 250, cost_price: 180, supplierName: "" });
    setAddModalOpen(true);
  };

  const openEditProduct = (item) => {
    setEditingItem(item);
    setNewItemForm({
      name: item.name || "",
      sku: item.sku || "",
      category: item.category || "General",
      stock: item.stock ?? 0,
      threshold: item.threshold ?? 20,
      price: item.price ?? 0,
      cost_price: item.cost_price ?? 0,
      supplierName: item.supplierName || "",
    });
    setAddModalOpen(true);
  };

  const handleAddProductSubmit = async (e) => {
    e?.preventDefault();
    if (!newItemForm.name.trim()) {
      showToast("Please enter a product name.", "error");
      return;
    }
    const fields = {
      name: newItemForm.name.trim(),
      ...(newItemForm.sku.trim() ? { sku: newItemForm.sku.trim() } : {}),
      category: newItemForm.category.trim() || "General",
      stock: Math.max(0, Number(newItemForm.stock) || 0),
      threshold: Math.max(1, Number(newItemForm.threshold) || 20),
      price: Math.max(0, Number(newItemForm.price) || 0),
      ...(canViewProfit ? { cost_price: Math.max(0, Number(newItemForm.cost_price) || 0) } : {}),
      supplierName: newItemForm.supplierName.trim() || "Local Supplier",
    };

    if (getAccessToken()) {
      try {
        if (editingItem) {
          let saved = fields;
          if (String(editingItem.id).length > 10) {
            const res = await inventoryUpdate(editingItem.id, fields);
            if (res) saved = { ...fields, ...res };
          }
          dispatch({ type: "UPDATE_INVENTORY_ITEM", id: editingItem.id, updates: saved });
          showToast(`Updated "${fields.name}".`);
          setEditingItem(null);
          setAddModalOpen(false);
          if (activeTab === "profitability") loadProfitability();
          return;
        }
        const created = await inventoryCreate(fields);
        dispatch({ type: "ADD_INVENTORY_ITEM", ...fields, ...created, id: created.id, sku: created.sku });
        showToast(`Added "${created.name}" (${created.sku}) to your inventory.`);
        setNewItemForm({ name: "", sku: "", category: "General", stock: 50, threshold: 20, price: 250, cost_price: 180, supplierName: "" });
        setAddModalOpen(false);
        return;
      } catch (err) {
        showToast(err.message || "Failed to save product.", "error");
        return;
      }
    }

    if (editingItem) {
      dispatch({ type: "UPDATE_INVENTORY_ITEM", id: editingItem.id, updates: fields });
      showToast(`Updated "${fields.name}".`);
      setEditingItem(null);
      setAddModalOpen(false);
      return;
    }
    dispatch({
      type: "ADD_INVENTORY_ITEM",
      ...fields,
    });
    showToast(`Added "${newItemForm.name.trim()}" to your inventory.`);
    setNewItemForm({ name: "", sku: "", category: "General", stock: 50, threshold: 20, price: 250, cost_price: 180, supplierName: "" });
    setAddModalOpen(false);
  };

  const persistImportedRows = async (rowsToSave) => {
    if (!getAccessToken()) {
      dispatch({ type: "IMPORT_INVENTORY_ITEMS", items: rowsToSave });
      return { saved: rowsToSave.length, skipped: 0 };
    }
    const saveRow = (row) => inventoryCreate({
      name: String(row.name).trim(),
      ...(row.sku ? { sku: String(row.sku).trim() } : {}),
      category: String(row.category || "General").trim() || "General",
      stock: Math.max(0, Number(row.stock) || 0),
      threshold: Math.max(1, Number(row.threshold) || 20),
      price: Math.max(0, Number(row.price) || 0),
      cost_price: Math.max(0, Number(row.cost_price ?? 0) || 0),
      supplierName: String(row.supplierName || "Local Supplier").trim() || "Local Supplier",
    }).then(() => true, () => false); // Duplicate/conflict rows count as skipped
    const valid = rowsToSave.filter((row) => row?.name);
    let saved = 0;
    // Save the first row alone so a shared supplier is created once, then the rest in parallel batches.
    if (valid.length && await saveRow(valid[0])) saved += 1;
    const BATCH = 5;
    for (let i = 1; i < valid.length; i += BATCH) {
      const results = await Promise.all(valid.slice(i, i + BATCH).map(saveRow));
      saved += results.filter(Boolean).length;
    }
    const fresh = await inventoryList().catch(() => null);
    if (Array.isArray(fresh)) {
      dispatch({ type: "SET_INVENTORY", items: fresh });
    }
    return { saved, skipped: rowsToSave.length - saved };
  };

  const importSummary = ({ saved, skipped }) => {
    const noun = (n) => `${n} product${n === 1 ? "" : "s"}`;
    if (saved === 0) return `No products imported. ${skipped ? `${noun(skipped)} skipped (already exist or invalid).` : ""}`;
    return `Imported ${noun(saved)}.${skipped ? ` ${noun(skipped)} skipped (already exist or invalid).` : ""}`;
  };

  const handleLoadSampleProducts = async () => {
    if (!getAccessToken()) {
      dispatch({ type: "LOAD_DEMO_DATA" });
      return;
    }
    const result = await persistImportedRows(INITIAL_INVENTORY);
    showToast(result.saved ? `Saved ${result.saved} sample products to your inventory.` : "Sample products are already in your inventory.");
  };

  const handleUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const csvText = String(reader.result || "");
      showToast(`Importing "${file.name}"… this can take a few seconds.`);
      try {
        const mapped = await agentMapCsv("inventory", csvText);
        if (Array.isArray(mapped?.normalized_rows) && mapped.normalized_rows.length > 0) {
          const result = await persistImportedRows(mapped.normalized_rows);
          showToast(`${importSummary(result)} ${result.saved ? mapped.notes || "" : ""}`.trim());
          return;
        }
      } catch {
        // Fallback to local heuristic mapper if offline
      }
      try {
        const rows = parseSimpleCsv(csvText);
        if (rows.length === 0) { showToast("The CSV file is empty."); return; }
        const { items, mapping } = mapInventoryCsv(rows);
        if (items.length === 0) {
          showToast("Couldn't detect any products in that file.");
          return;
        }
        const result = await persistImportedRows(items);
        const matched = Object.entries(mapping).map(([field, col]) => `${field}←${col}`).join(", ");
        showToast(`${importSummary(result)}${result.saved ? ` Matched: ${matched}` : ""}`);
      } catch { showToast("Couldn't parse that CSV. Check its headers and quoted fields."); }
    };
    reader.readAsText(file);
    e.target.value = "";
  };

  const exportCsv = () => {
    // Quote every field so names with commas or quotes survive, and use headers
    // the importer recognises so an export can be re-imported as-is.
    const cell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const header = ["name", "sku", "category", "stock", "threshold", "price", ...(canViewProfit ? ["cost_price"] : []), "supplier", "trend", "status"];
    const rows = items.map((i) => [
      i.name, i.sku || "", i.category || "", i.stock, i.threshold, i.price ?? "",
      ...(canViewProfit ? [i.cost_price ?? ""] : []),
      i.supplierName || "", i.trend || "flat", invStatus(i),
    ].map(cell).join(","));
    downloadTextFile("vantage-inventory-export.csv", [header.join(","), ...rows].join("\n"));
    showToast("Inventory exported.");
  };

  const handleConfirmReorder = (itemId, details) => {
    dispatch({
      type: "SEND_SUPPLIER_REORDER",
      itemId,
      supplierName: details.supplierName,
      qty: details.qty,
      channel: details.channel,
      message: details.message,
    });
  };

  const openAgentWithPrompt = (prompt) => {
    setAgentInitialPrompt(prompt);
    setAgentOpen(true);
  };

  return (
    <ViewWrap title="Inventory Optimization" subtitle="Live stock levels against AI-computed reorder thresholds.">
      {/* Top action toolbar */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 16 }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <Btn variant="primary" size="sm" onClick={openAddProduct}><Plus size={14} /> Add Product</Btn>
          <input ref={fileInputRef} type="file" accept=".csv,.txt" style={{ display: "none" }} onChange={handleUpload} />
          <Btn variant="ghost" size="sm" onClick={() => fileInputRef.current?.click()}><UploadCloud size={14} /> Import stock CSV</Btn>
          <Btn variant="ghost" size="sm" onClick={exportCsv}><FileDown size={14} /> Export data</Btn>
        </div>

        {/* Talk to Agent Button */}
        <button
          onClick={() => {
            setAgentInitialPrompt("");
            setAgentOpen(true);
          }}
          className="vantage-focus"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 8,
            padding: "8px 16px",
            borderRadius: 10,
            border: "1px solid rgba(184, 127, 4, 0.3)",
            background: "linear-gradient(135deg, #FFF9EB 0%, #FCEFC7 100%)",
            color: C.navyDeep,
            fontWeight: 700,
            fontSize: 13.5,
            cursor: "pointer",
            boxShadow: "0 2px 8px rgba(227, 160, 8, 0.2)",
            transition: "all .15s ease",
          }}
        >
          <Sparkles size={16} color={C.amberDeep} />
          Talk to Agent
          <span style={{ fontSize: 10.5, background: C.amberDeep, color: "#fff", padding: "1px 6px", borderRadius: 999, fontWeight: 700 }}>
            Inventory
          </span>
        </button>
      </div>

      {/* Low stock alert banner */}
      {lowCount > 0 && (
        <div style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 10,
          background: C.coralSoft,
          color: C.coral,
          padding: "10px 16px",
          borderRadius: 12,
          fontSize: 13.5,
          fontWeight: 600,
          marginBottom: 16,
          flexWrap: "wrap",
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <AlertTriangle size={18} />
            <span>{lowCount} item{lowCount > 1 ? "s" : ""} below the reorder threshold — stock needs replenishment.</span>
          </div>
          <button
            onClick={() => openAgentWithPrompt("Reorder all low stock items now")}
            className="vantage-focus"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              background: C.coral,
              color: "#fff",
              border: "none",
              padding: "6px 12px",
              borderRadius: 8,
              fontSize: 12,
              fontWeight: 700,
              cursor: "pointer",
            }}
          >
            <Sparkles size={13} /> Reorder with Agent
          </button>
        </div>
      )}

      {/* Tabs: Stock vs Product Profitability (Owner / Manager only) */}
      {canViewProfit && (
        <div style={{ display: "flex", gap: 6, background: C.bg, borderRadius: 10, padding: 4, width: "fit-content", marginBottom: 16 }}>
          <button
            className="vantage-focus"
            onClick={() => setActiveTab("stock")}
            style={{
              padding: "7px 14px", borderRadius: 8, border: "none", fontSize: 12.5, fontWeight: 700, cursor: "pointer",
              background: activeTab === "stock" ? "#fff" : "transparent",
              color: activeTab === "stock" ? C.navy : C.inkFaint,
            }}
          >
            <Package size={13} style={{ verticalAlign: "-2px", marginRight: 6 }} />
            Inventory Stock ({items.length})
          </button>
          <button
            className="vantage-focus"
            onClick={() => setActiveTab("profitability")}
            style={{
              padding: "7px 14px", borderRadius: 8, border: "none", fontSize: 12.5, fontWeight: 700, cursor: "pointer",
              background: activeTab === "profitability" ? "#fff" : "transparent",
              color: activeTab === "profitability" ? C.navy : C.inkFaint,
            }}
          >
            <BarChart3 size={13} style={{ verticalAlign: "-2px", marginRight: 6 }} />
            Product Profitability
          </button>
        </div>
      )}

      {activeTab === "profitability" && canViewProfit ? (
        <div style={{ marginBottom: 20 }}>
          {profitReport?.summary && (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12, marginBottom: 16 }}>
              {[
                { label: "Total Revenue", val: `₨${Number(profitReport.summary.total_revenue || 0).toLocaleString()}`, color: C.navy },
                { label: "Total Cost (COGS)", val: `₨${Number(profitReport.summary.total_cost || 0).toLocaleString()}`, color: C.inkSoft },
                { label: "Total Profit", val: `₨${Number(profitReport.summary.total_profit || 0).toLocaleString()}`, color: (profitReport.summary.total_profit || 0) >= 0 ? "#0A7873" : C.coral },
                { label: "Overall Margin", val: `${profitReport.summary.overall_margin ?? 0}%`, color: C.amberDeep },
              ].map((kpi) => (
                <Card key={kpi.label} style={{ padding: 14 }}>
                  <div style={{ fontSize: 11.5, fontWeight: 700, color: C.inkFaint }}>{kpi.label}</div>
                  <div className="font-mono" style={{ fontSize: 20, fontWeight: 800, color: kpi.color, marginTop: 4 }}>{kpi.val}</div>
                </Card>
              ))}
            </div>
          )}

          <Card style={{ padding: 0, overflow: "hidden" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "12px 16px", borderBottom: `1px solid ${C.line}`, flexWrap: "wrap", gap: 10 }}>
              <div style={{ fontWeight: 700, fontSize: 14.5, color: C.navy }}>Product Profitability & Margins</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <select
                  value={profitCategory}
                  onChange={(e) => setProfitCategory(e.target.value)}
                  style={{ padding: "6px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 12.5, background: "#fff" }}
                >
                  <option value="all">All Categories</option>
                  {[...new Set(items.map((i) => i.category).filter(Boolean))].map((cat) => (
                    <option key={cat} value={cat}>{cat}</option>
                  ))}
                </select>
                <select
                  value={profitSort}
                  onChange={(e) => setProfitSort(e.target.value)}
                  style={{ padding: "6px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 12.5, background: "#fff" }}
                >
                  <option value="total_profit:desc">Most Profitable</option>
                  <option value="units_sold:desc">Highest Selling</option>
                  <option value="profit_margin:desc">Highest Profit Margin</option>
                  <option value="profit_margin:asc">Lowest Profit Margin</option>
                  <option value="total_profit:asc">Lowest Profit</option>
                </select>
              </div>
            </div>
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                <thead>
                  <tr style={{ background: C.bg, textAlign: "left" }}>
                    {["Product", "Purchase Price", "Selling Price", "Profit / Unit", "Margin %", "Units Sold", "Total Revenue", "Total Cost", "Total Profit"].map((h) => (
                      <th key={h} style={{ padding: "10px 14px", color: C.inkFaint, fontWeight: 700, fontSize: 11.5 }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {profitLoading ? (
                    <tr><td colSpan={9} style={{ padding: 24, textAlign: "center", color: C.inkFaint }}>Loading profitability metrics...</td></tr>
                  ) : (profitReport?.products || []).length === 0 ? (
                    <tr><td colSpan={9} style={{ padding: 24, textAlign: "center", color: C.inkFaint }}>No products found for profitability analysis.</td></tr>
                  ) : (
                    (profitReport?.products || []).map((p) => (
                      <tr key={p.product_id} style={{ borderTop: `1px solid ${C.line}` }}>
                        <td style={{ padding: "10px 14px" }}>
                          <div style={{ fontWeight: 600, color: C.navy }}>{p.name}</div>
                          <div style={{ fontSize: 11, color: C.inkFaint }}>{p.sku} · {p.category}</div>
                        </td>
                        {Number(p.purchase_price) > 0 ? (
                          <td style={{ padding: "10px 14px" }} className="font-mono">₨{Number(p.purchase_price).toLocaleString()}</td>
                        ) : (
                          <td style={{ padding: "10px 14px", color: C.inkFaint, fontSize: 12 }}>Not set</td>
                        )}
                        <td style={{ padding: "10px 14px" }} className="font-mono">₨{Number(p.selling_price).toLocaleString()}</td>
                        {Number(p.purchase_price) > 0 ? (
                          <>
                            <td style={{ padding: "10px 14px", color: p.profit_per_unit >= 0 ? "#0A7873" : C.coral, fontWeight: 700 }} className="font-mono">
                              ₨{Number(p.profit_per_unit).toLocaleString()}
                            </td>
                            <td style={{ padding: "10px 14px" }} className="font-mono">{p.profit_margin}%</td>
                          </>
                        ) : (
                          <>
                            <td style={{ padding: "10px 14px", color: C.inkFaint }} className="font-mono">—</td>
                            <td style={{ padding: "10px 14px", color: C.inkFaint }} className="font-mono">—</td>
                          </>
                        )}
                        <td style={{ padding: "10px 14px" }} className="font-mono">{p.units_sold}</td>
                        <td style={{ padding: "10px 14px" }} className="font-mono">₨{Number(p.total_revenue).toLocaleString()}</td>
                        <td style={{ padding: "10px 14px" }} className="font-mono">₨{Number(p.total_cost).toLocaleString()}</td>
                        <td style={{ padding: "10px 14px", color: p.total_profit >= 0 ? "#0A7873" : C.coral, fontWeight: 800 }} className="font-mono">
                          ₨{Number(p.total_profit).toLocaleString()}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      ) : (
      /* Main Inventory Table */
      <Card style={{ padding: 0, overflow: "hidden" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13.5 }}>
          <thead>
            <tr style={{ background: C.bg, textAlign: "left" }}>
              {[
                "Product",
                "Primary Supplier",
                "Selling Price",
                ...(canViewProfit ? ["Purchase Price", "Profit / Unit"] : []),
                "Stock",
                "Reorder threshold",
                "Demand trend",
                "Status",
                "Actions",
              ].map((h) => (
                <th key={h} style={{ padding: "11px 16px", color: C.inkFaint, fontWeight: 700, fontSize: 12, textAlign: h === "Actions" ? "right" : "left" }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={canViewProfit ? 10 : 8} style={{ padding: "48px 20px", textAlign: "center", color: C.inkSoft }}>
                  <Package size={36} color={C.inkFaint} style={{ marginBottom: 12 }} />
                  <div style={{ fontWeight: 700, fontSize: 15, color: C.navy, marginBottom: 4 }}>
                    Your store inventory is empty
                  </div>
                  <div style={{ fontSize: 13, color: C.inkFaint, maxWidth: 420, margin: "0 auto 16px" }}>
                    Get started by adding your store's products or importing from CSV. You can also load sample items to test.
                  </div>
                  <div style={{ display: "inline-flex", gap: 10 }}>
                    <Btn variant="primary" size="sm" onClick={openAddProduct}>
                      <Plus size={14} /> Add Product
                    </Btn>
                    <Btn variant="ghost" size="sm" onClick={handleLoadSampleProducts}>
                      <Sparkles size={14} /> Load Sample Products
                    </Btn>
                  </div>
                </td>
              </tr>
            ) : (
              items.map((i) => {
              const status = invStatus(i);
              const TrendIcon = i.trend === "up" ? TrendingUp : i.trend === "down" ? TrendingDown : MinusCircle;
              return (
                <tr key={i.id} style={{ borderTop: `1px solid ${C.line}` }}>
                  <td style={{ padding: "12px 16px" }}>
                    <div style={{ fontWeight: 600, color: C.navy }}>{i.name}</div>
                    <div style={{ fontSize: 11.5, color: C.inkFaint }}>{i.sku} · {i.category}</div>
                  </td>
                  <td style={{ padding: "12px 16px" }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: C.inkSoft }}>{i.supplierName}</div>
                    <div style={{ fontSize: 11, color: C.inkFaint }}>{i.supplierEmail || "No contact email"}</div>
                  </td>
                  <td style={{ padding: "12px 16px" }} className="font-mono">₨{Number(i.price || 0).toLocaleString()}</td>
                  {canViewProfit && (() => {
                    const cost = Number(i.cost_price || 0);
                    const sell = Number(i.price || 0);
                    const ppu = sell - cost;
                    const margin = sell > 0 ? ((ppu / sell) * 100).toFixed(1) : "0.0";
                    if (cost <= 0) {
                      // No purchase cost recorded: don't present selling price as 100% profit.
                      return (
                        <>
                          <td style={{ padding: "12px 16px", color: C.inkFaint, fontSize: 12 }}>Not set</td>
                          <td style={{ padding: "12px 16px", color: C.inkFaint }} className="font-mono">—</td>
                        </>
                      );
                    }
                    return (
                      <>
                        <td style={{ padding: "12px 16px" }} className="font-mono">₨{cost.toLocaleString()}</td>
                        <td style={{ padding: "12px 16px", color: ppu >= 0 ? "#0A7873" : C.coral, fontWeight: 700 }} className="font-mono">
                          ₨{ppu.toLocaleString()} <span style={{ fontSize: 11, fontWeight: 500, color: C.inkFaint }}>({margin}%)</span>
                        </td>
                      </>
                    );
                  })()}
                  <td style={{ padding: "12px 16px" }} className="font-mono">
                    <span style={{ fontWeight: 700, color: status !== "ok" ? C.coral : C.ink }}>{i.stock}</span>
                  </td>
                  <td style={{ padding: "12px 16px" }} className="font-mono">{i.threshold}</td>
                  <td style={{ padding: "12px 16px" }}><TrendIcon size={15} color={i.trend === "down" ? C.coral : i.trend === "up" ? "#0A7873" : C.inkFaint} /></td>
                  <td style={{ padding: "12px 16px" }}><Badge tone={status}>{status}</Badge></td>
                  <td style={{ padding: "12px 16px", textAlign: "right" }}>
                    {status !== "ok" && !i.reordered && (
                      <div style={{ display: "inline-flex", gap: 6 }}>
                        <Btn
                          variant="primary"
                          size="sm"
                          onClick={() => setSelectedReorderItem(i)}
                        >
                          <Sparkles size={13} /> Reorder from Supplier
                        </Btn>
                      </div>
                    )}
                    {i.reordered && (
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 5, color: "#0A7873", fontWeight: 700, fontSize: 12.5, background: C.tealSoft, padding: "4px 10px", borderRadius: 999 }}>
                        <Truck size={13} /> Reorder placed
                      </span>
                    )}
                    <div style={{ display: "inline-flex", gap: 6, marginLeft: 8 }}>
                      <Btn variant="ghost" size="sm" onClick={() => openEditProduct(i)} title={`Edit ${i.name}`}><Pencil size={14} /> Edit</Btn>
                      <Btn variant="ghost" size="sm" onClick={async () => {
                        if (window.confirm(`Delete "${i.name}" from inventory?`)) {
                          if (getAccessToken() && String(i.id).length > 10) {
                            await inventoryDelete(i.id).catch(() => {});
                          }
                          dispatch({ type: "DELETE_INVENTORY_ITEM", id: i.id });
                          showToast(`Deleted "${i.name}" from inventory.`);
                        }
                      }} title={`Delete ${i.name}`}><Trash2 size={14} /> Delete</Btn>
                    </div>
                  </td>
                </tr>
              );
            }))}
          </tbody>
        </table>
      </Card>
      )}

      {/* Supplier Directory Quick Card */}
      <div style={{ marginTop: 20 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
          <div style={{ fontWeight: 700, fontSize: 15, color: C.navy }}>Approved Suppliers Directory</div>
          <button
            onClick={() => openAgentWithPrompt("Show all suppliers and contacts")}
            className="vantage-focus"
            style={{ fontSize: 12.5, color: C.amberDeep, fontWeight: 700, background: "none", border: "none", cursor: "pointer" }}
          >
            Ask Agent about Suppliers →
          </button>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: 12 }}>
          {suppliers.map((s) => (
            <Card key={s.id} style={{ padding: 14 }}>
              <div style={{ fontWeight: 700, fontSize: 13.5, color: C.navy }}>{s.name}</div>
              <div style={{ fontSize: 12, color: C.inkSoft, marginTop: 2 }}>Attn: {s.contactPerson}</div>
              <div style={{ fontSize: 11.5, color: C.inkFaint, marginTop: 4 }}>{s.email} · {s.phone}</div>
              <div style={{ fontSize: 11, color: "#0A7873", fontWeight: 600, marginTop: 6, background: C.tealSoft, padding: "2px 6px", borderRadius: 4, width: "fit-content" }}>
                Terms: {s.paymentTerms}
              </div>
            </Card>
          ))}
        </div>
      </div>

      {/* Reorder Supplier Modal */}
      <ReorderSupplierModal
        open={!!selectedReorderItem}
        item={selectedReorderItem}
        suppliers={suppliers}
        onClose={() => setSelectedReorderItem(null)}
        onConfirmReorder={handleConfirmReorder}
        showToast={showToast}
      />

      {/* Domain Agent Drawer (Strict Inventory Mode) */}
      <DomainAgentDrawer
        open={agentOpen}
        onClose={() => setAgentOpen(false)}
        domain="inventory"
        showToast={showToast}
        initialPrompt={agentInitialPrompt}
      />

      {/* Add Product Modal */}
      {addModalOpen && (
        <div style={{
          position: "fixed", inset: 0, background: "rgba(15, 23, 42, 0.45)", backdropFilter: "blur(4px)",
          display: "flex", alignItems: "center", justifyContent: "center", zIndex: 9999, padding: 16,
        }}>
          <div style={{
            background: "#fff", borderRadius: 16, width: "100%", maxWidth: 460, boxShadow: "0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 10px 10px -5px rgba(0, 0, 0, 0.04)",
            overflow: "hidden", border: `1px solid ${C.line}`,
          }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "16px 20px", borderBottom: `1px solid ${C.line}`, background: C.bg }}>
              <div style={{ fontWeight: 700, fontSize: 16, color: C.navy, display: "flex", alignItems: "center", gap: 8 }}>
                <Package size={18} color={C.amberDeep} /> {editingItem ? "Edit Store Product" : "Add New Store Product"}
              </div>
              <button onClick={() => setAddModalOpen(false)} style={{ background: "none", border: "none", cursor: "pointer", color: C.inkFaint }}>
                <X size={18} />
              </button>
            </div>

            <form onSubmit={handleAddProductSubmit} style={{ padding: 20, display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Product Name *</label>
                <input
                  type="text"
                  required
                  placeholder="e.g. Classic White Sneakers"
                  value={newItemForm.name}
                  onChange={(e) => setNewItemForm({ ...newItemForm, name: e.target.value })}
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                />
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                <div>
                  <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Product SKU</label>
                  <input
                    type="text"
                    placeholder="Auto-generated if blank"
                    value={newItemForm.sku}
                    onChange={(e) => setNewItemForm({ ...newItemForm, sku: e.target.value })}
                    style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                  />
                </div>
                <div>
                  <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Category</label>
                  <input
                    type="text"
                    placeholder="e.g. Footwear, Apparel, General"
                    value={newItemForm.category}
                    onChange={(e) => setNewItemForm({ ...newItemForm, category: e.target.value })}
                    style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                  />
                </div>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: canViewProfit ? "1fr 1fr" : "1fr", gap: 12 }}>
                {canViewProfit && (
                  <div>
                    <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Purchase Price / Cost (₨)</label>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      placeholder="180"
                      value={newItemForm.cost_price}
                      onChange={(e) => setNewItemForm({ ...newItemForm, cost_price: e.target.value })}
                      style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                    />
                  </div>
                )}
                <div>
                  <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Selling Price (₨)</label>
                  <input
                    type="number"
                    min="0"
                    step="0.01"
                    placeholder="450"
                    value={newItemForm.price}
                    onChange={(e) => setNewItemForm({ ...newItemForm, price: e.target.value })}
                    style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                  />
                </div>
              </div>

              {canViewProfit && (() => {
                const sell = Number(newItemForm.price) || 0;
                const cost = Number(newItemForm.cost_price) || 0;
                const ppu = sell - cost;
                const margin = sell > 0 ? ((ppu / sell) * 100).toFixed(1) : "0.0";
                return (
                  <div style={{ background: C.bg, padding: "8px 12px", borderRadius: 8, fontSize: 12, display: "flex", justifyContent: "space-between", color: C.inkSoft }}>
                    <span>Profit / Unit: <strong style={{ color: ppu >= 0 ? "#0A7873" : C.coral }}>₨{ppu.toLocaleString()}</strong></span>
                    <span>Margin: <strong>{margin}%</strong></span>
                  </div>
                );
              })()}

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                <div>
                  <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>{editingItem ? "Current Stock Units" : "Initial Stock Units"}</label>
                  <input
                    type="number"
                    min="0"
                    placeholder="50"
                    value={newItemForm.stock}
                    onChange={(e) => setNewItemForm({ ...newItemForm, stock: e.target.value })}
                    style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                  />
                </div>
                <div>
                  <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Reorder Alert Threshold</label>
                  <input
                    type="number"
                    min="1"
                    placeholder="20"
                    value={newItemForm.threshold}
                    onChange={(e) => setNewItemForm({ ...newItemForm, threshold: e.target.value })}
                    style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                  />
                </div>
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: C.ink, marginBottom: 5 }}>Supplier Name</label>
                <input
                  type="text"
                  placeholder="e.g. Al-Baraka Grain Mills, Direct / Local"
                  value={newItemForm.supplierName}
                  onChange={(e) => setNewItemForm({ ...newItemForm, supplierName: e.target.value })}
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
                />
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 8 }}>
                <Btn type="button" variant="ghost" size="sm" onClick={() => setAddModalOpen(false)}>Cancel</Btn>
                <Btn type="submit" variant="primary" size="sm">{editingItem ? <Pencil size={14} /> : <Plus size={14} />} {editingItem ? "Save Changes" : "Save Product"}</Btn>
              </div>
            </form>
          </div>
        </div>
      )}
    </ViewWrap>
  );
}
