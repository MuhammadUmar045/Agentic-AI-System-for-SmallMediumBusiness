import React, { useState, useRef, useEffect, useCallback } from "react";
import {
  UploadCloud, FileDown, AlertTriangle, Sparkles, Package, PackageCheck, PackageX,
  Truck, Plus, X, Pencil, Trash2, BarChart3, Search, ArrowDownUp, ChevronDown, Boxes,
} from "lucide-react";
import "./InventoryView.css";
import { INITIAL_INVENTORY } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { invStatus, parseSimpleCsv, mapInventoryCsv, downloadTextFile } from "../utils/helpers.js";
import { agentMapCsv, getAccessToken, inventoryList, inventoryCreate, inventoryUpdate, inventoryDelete, inventoryProfitability } from "../utils/api.js";
import DomainAgentDrawer from "./DomainAgentDrawer.jsx";
import ReorderSupplierModal from "./ReorderSupplierModal.jsx";

const stockFilters = [
  ["all", "All products", Boxes], ["ok", "In stock", PackageCheck],
  ["low", "Low stock", AlertTriangle], ["out", "Out of stock", PackageX],
];
const stockGroup = item => item.stock <= 0 ? "out" : invStatus(item) === "ok" ? "ok" : "low";
const money = value => "₨" + Number(value || 0).toLocaleString("en-US", { maximumFractionDigits: 2 });

function StockRow({ item, canViewProfit, open, toggle, openEditProduct, deleteItem, setSelectedReorderItem }) {
  const group = stockGroup(item);
  const label = group === "out" ? "Out of stock" : invStatus(item) === "critical" ? "Critical" : group === "low" ? "Low stock" : "In stock";
  const profit = item.price - (item.cost_price || 0);
  const needsOrder = group !== "ok" && !item.reordered;
  return (
    <article className="inv-product" data-tone={label === "Critical" ? "out" : group}>
      <div className="inv-line">
        <button className="inv-name" aria-expanded={open} onClick={toggle}>
          <ChevronDown/><span>{item.name}<small>{[item.sku, item.category].filter(Boolean).join(" · ")}</small></span>
        </button>
        <div className="inv-supplier">{item.supplierName || "No supplier"}</div>
        <div className="inv-price"><span className="inv-caption">Price</span>{money(item.price)}
          {canViewProfit && <small>Cost {money(item.cost_price)}</small>}
        </div>
        {canViewProfit && <div className="inv-margin" data-negative={profit < 0}>
          <span className="inv-caption">Profit / unit</span>{money(profit)}
          <small>{item.price > 0 ? (profit * 100 / item.price).toFixed(1) + "%" : "—"}</small>
        </div>}
        <div className="inv-stock"><span className="inv-caption">Stock</span>{item.stock} <small>Min {item.threshold}</small>
          <div className="inv-level"><i style={{width: Math.min(100, Math.max(0, item.stock * 50 / Math.max(1, item.threshold))) + "%"}}/></div>
        </div>
        <div className="inv-status"><span>{label}</span>{item.reordered && <small>Reordered</small>}</div>
        <div className="inv-row-actions">
          {needsOrder && <button className="inv-order" onClick={() => setSelectedReorderItem(item)} aria-label={`Reorder ${item.name}`}><Truck/>Reorder</button>}
          <button aria-label={`Edit ${item.name}`} title="Edit product" onClick={() => openEditProduct(item)}><Pencil/><span>Edit</span></button>
          <button className="inv-delete" aria-label={`Delete ${item.name}`} title="Delete product" onClick={() => deleteItem(item)}><Trash2/><span>Delete</span></button>
        </div>
      </div>
      {open && <div className="inv-details">
        <div><small>Supplier contact</small>{item.supplierEmail || "Unavailable"}</div>
        <div><small>Demand trend</small>{({up: "Rising", down: "Falling", flat: "Steady"})[item.trend] || "No data"}</div>
        <div><small>Reorder threshold</small>{item.threshold} units</div>
      </div>}
    </article>
  );
}

function Profitability({ profitReport, profitLoading, profitSort, setProfitSort, profitCategory, setProfitCategory, categories }) {
  const summary = profitReport?.summary;
  return <>
    {summary && <div className="inv-summary">
      {[["Revenue",money(summary.total_revenue)],["Total cost",money(summary.total_cost)],["Total profit",money(summary.total_profit)],["Margin", (summary.overall_margin ?? 0) + "%"]].map(([label,value]) =>
        <div key={label}>{label}<strong>{value}</strong></div>)}
    </div>}
    <section className="inv-panel">
      <div className="inv-tools">
        <select aria-label="Profit category" value={profitCategory} onChange={e => setProfitCategory(e.target.value)}>
          <option value="all">All categories</option>
          {categories.map(c => <option key={c}>{c}</option>)}
        </select>
        <select aria-label="Sort profitability" value={profitSort} onChange={e => setProfitSort(e.target.value)}>
          <option value="total_profit:desc">Most profitable</option>
          <option value="units_sold:desc">Highest selling</option>
          <option value="profit_margin:desc">Highest margin</option>
          <option value="profit_margin:asc">Lowest margin</option>
          <option value="total_profit:asc">Lowest profit</option>
        </select>
      </div>
      {profitLoading || !profitReport?.products?.length ?
        <div className="inv-empty" role="status">{profitLoading ? "Loading profitability…" : "No products found."}</div> :
        profitReport.products.map(p => <article key={p.product_id} className="inv-report">
          <div>{p.name}<small>{[p.sku,p.category].filter(Boolean).join(" · ")}</small></div>
          <div><small>Price / cost</small>{money(p.selling_price)} / {money(p.purchase_price)}</div>
          <div><small>Profit / unit</small>{money(p.profit_per_unit)} ({p.profit_margin}%)</div>
          <div><small>Units sold</small>{p.units_sold}</div>
          <div><small>Revenue</small>{money(p.total_revenue)}</div>
          <div><small>Total cost</small>{money(p.total_cost)}</div>
          <div className="inv-margin" data-negative={p.total_profit < 0}><small>Total profit</small>{money(p.total_profit)}</div>
        </article>)}
    </section>
  </>;
}

function ProductDialog({ editing, values, setValues, onClose, onSubmit, canViewProfit, saving, error }) {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const fields = [
    ["name","Product name","Classic white sneakers"], ["sku","SKU","Auto-generated"],
    ["category","Category","General"], ["stock","Stock on hand",0], ["threshold","Reorder level",1],
    ["price","Selling price (₨)",0], ...(canViewProfit ? [["cost_price","Purchase cost (₨)",0]] : []),
    ["supplierName","Supplier","Local Supplier"],
  ];
  return <dialog ref={ref} aria-labelledby="product-title" className="inv-dialog" onCancel={e => { e.preventDefault(); if (!saving) onClose(); }}>
    <form onSubmit={onSubmit}>
      <header><h2 id="product-title">{editing ? "Edit product" : "Add product"}</h2>
        <button type="button" aria-label="Close" onClick={onClose} disabled={saving}><X/></button>
      </header>
      <div className="inv-fields">
        {fields.map(([key,label,hint]) => {
          const numeric = typeof hint === "number";
          return <label key={key} className={["name","supplierName"].includes(key) ? "inv-wide" : ""}>{label}
            <input type={numeric ? "number" : "text"} min={numeric ? hint : undefined} required={numeric || key === "name"}
              step={key.endsWith("price") ? "0.01" : undefined} placeholder={numeric ? undefined : hint}
              value={values[key]} onChange={e => setValues({...values,[key]:e.target.value})}/>
          </label>;
        })}
        {canViewProfit && <div className="inv-wide inv-estimate">Profit per unit <b>{money(values.price - values.cost_price)}</b></div>}
        {error && <div role="alert" className="inv-wide">{error}</div>}
      </div>
      <footer><button type="button" onClick={onClose} disabled={saving}>Cancel</button>
        <button className="inv-primary" disabled={saving}>{saving ? "Saving…" : editing ? "Save changes" : "Save product"}</button>
      </footer>
    </form>
  </dialog>;
}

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
    setSaveError("");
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
    setSaveError("");
    setAddModalOpen(true);
  };

  const handleAddProductSubmit = async (e) => {
    e?.preventDefault();
    if (!newItemForm.name.trim()) {
      setSaveError("Please enter a product name.");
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
        resetFilters();
        if (activeTab === "profitability") loadProfitability();
        showToast(`Added "${created.name}" (${created.sku}) to your inventory.`);
        setNewItemForm({ name: "", sku: "", category: "General", stock: 50, threshold: 20, price: 250, cost_price: 180, supplierName: "" });
        setAddModalOpen(false);
        return;
      } catch (err) {
        setSaveError(err.message || "Failed to save product.");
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
    resetFilters();
    showToast(`Added "${newItemForm.name.trim()}" to your inventory.`);
    setNewItemForm({ name: "", sku: "", category: "General", stock: 50, threshold: 20, price: 250, cost_price: 180, supplierName: "" });
    setAddModalOpen(false);
  };

  const persistImportedRows = async (rowsToSave) => {
    if (!getAccessToken()) {
      dispatch({ type: "IMPORT_INVENTORY_ITEMS", items: rowsToSave });
      return;
    }
    for (const row of rowsToSave) {
      if (!row?.name) continue;
      try {
        await inventoryCreate({
          name: String(row.name).trim(),
          ...(row.sku ? { sku: String(row.sku).trim() } : {}),
          category: String(row.category || "General").trim() || "General",
          stock: Math.max(0, Number(row.stock) || 0),
          threshold: Math.max(1, Number(row.threshold) || 20),
          price: Math.max(0, Number(row.price) || 0),
          cost_price: Math.max(0, Number(row.cost_price ?? 0) || 0),
          supplierName: String(row.supplierName || "Local Supplier").trim() || "Local Supplier",
        });
      } catch {
        // Ignore duplicate/conflict rows
      }
    }
    const fresh = await inventoryList().catch(() => null);
    if (Array.isArray(fresh)) {
      dispatch({ type: "SET_INVENTORY", items: fresh });
    }
  };

  const handleLoadSampleProducts = async () => {
    if (!getAccessToken()) {
      dispatch({ type: "LOAD_DEMO_DATA" });
      return;
    }
    await persistImportedRows(INITIAL_INVENTORY);
    showToast("Sample products saved to your database inventory.");
  };

  const handleUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const csvText = String(reader.result || "");
      try {
        const mapped = await agentMapCsv("inventory", csvText);
        if (Array.isArray(mapped?.normalized_rows) && mapped.normalized_rows.length > 0) {
          await persistImportedRows(mapped.normalized_rows);
          showToast(`Imported ${mapped.normalized_rows.length} product(s). ${mapped.notes || ""}`);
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
        await persistImportedRows(items);
        const matched = Object.entries(mapping).map(([field, col]) => `${field}←${col}`).join(", ");
        showToast(`Imported ${items.length} product${items.length === 1 ? "" : "s"}. Matched: ${matched}`);
      } catch { showToast("Couldn't parse that CSV. Check its headers and quoted fields."); }
    };
    reader.readAsText(file);
    e.target.value = "";
  };

  const exportCsv = () => {
    const header = "name,sku,stock,threshold,supplier,trend,status";
    const rows = items.map((i) => `${i.name},${i.sku || ""},${i.stock},${i.threshold},${i.supplierName || ""},${i.trend},${invStatus(i)}`);
    downloadTextFile("vantage-inventory-export.csv", [header, ...rows].join("\n"));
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

  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [filter, setFilter] = useState("all");
  const [sort, setSort] = useState("default");
  const [expanded, setExpanded] = useState(null);
  const [page, setPage] = useState(0);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const categories = [...new Set(items.map(i => i.category).filter(Boolean))].sort();
  const counts = { all: items.length, ok: 0, low: 0, out: 0 };
  const term = query.trim().toLowerCase();
  const results = items.filter(item => {
    const status = stockGroup(item);
    counts[status]++;
    return (filter === "all" || filter === status)
      && (!category || item.category === category)
      && (!term || [item.name, item.sku, item.supplierName, item.category].some(v => v?.toLowerCase().includes(term)));
  });
  if (sort === "name") results.sort((a,b) => a.name.localeCompare(b.name));
  if (sort === "stock") results.sort((a,b) => a.stock - b.stock);
  if (sort === "price") results.sort((a,b) => b.price - a.price);
  const pageSize = 20;
  const currentPage = Math.min(page, Math.max(0, Math.ceil(results.length / pageSize) - 1));
  const start = currentPage * pageSize;
  const resetFilters = () => {
    setQuery("");
    setCategory("");
    setFilter("all");
    setPage(0);
  };
  const deleteItem = async item => {
    if (!window.confirm(`Delete "${item.name}" from inventory?`)) return;
    try {
      if (getAccessToken() && String(item.id).length > 10) await inventoryDelete(item.id);
      dispatch({ type: "DELETE_INVENTORY_ITEM", id: item.id });
      showToast(`Deleted "${item.name}" from inventory.`);
    } catch (error) {
      showToast(error.message || "Unable to delete product.");
    }
  };

  return (
    <main className="inventory">
      <div className="inv-shell">
        <header className="inv-header">
          <div>
            <h1>Inventory</h1>
            <p>Manage products, track stock and plan reorders.</p>
          </div>
          <div className="inv-actions">
            <input ref={fileInputRef} type="file" accept=".csv,.txt" hidden onChange={handleUpload} />
            <button onClick={() => fileInputRef.current?.click()}><UploadCloud/>Import CSV</button>
            <button onClick={exportCsv} disabled={!items.length}><FileDown/>Export CSV</button>
            <button className="inv-ai" onClick={() => openAgentWithPrompt("")}><Sparkles/>Ask agent</button>
            <button className="inv-primary" onClick={openAddProduct}><Plus/>Add product</button>
          </div>
        </header>
        <div className="inv-tabs">
          <button aria-pressed={activeTab === "stock"} onClick={() => setActiveTab("stock")}><Package/>Stock</button>
          {canViewProfit && <button aria-pressed={activeTab === "profitability"} onClick={() => setActiveTab("profitability")}><BarChart3/>Profitability</button>}
          {lowCount > 0 && activeTab === "stock" && (
            <button className="inv-replenish" onClick={() => openAgentWithPrompt("Reorder all low stock items now")}>
              <Sparkles/>Reorder with agent ({lowCount})
            </button>
          )}
        </div>
        {activeTab === "profitability" && canViewProfit ? (
          <Profitability {...{ profitReport, profitLoading, profitSort, setProfitSort, profitCategory, setProfitCategory, categories }} />
        ) : <>
          <div className="inv-summary" aria-label="Filter by stock level">
            {stockFilters.map(([key, label, Icon]) => (
              <button key={key} data-tone={key} aria-pressed={filter === key}
                onClick={() => { setFilter(filter === key ? "all" : key); setPage(0); }}>
                <span className="inv-symbol"><Icon/></span>
                <span>{label}<strong>{counts[key].toLocaleString()}</strong></span>
              </button>
            ))}
          </div>
          <section className="inv-panel">
            <div className="inv-tools">
              <label className="inv-search">
                <Search/><input aria-label="Search inventory" placeholder="Search products, SKU or supplier" value={query}
                  onChange={e => { setQuery(e.target.value); setPage(0); }}/>
                {query && <button aria-label="Clear search" onClick={() => { setQuery(""); setPage(0); }}><X/></button>}
              </label>
              <select aria-label="Category" value={category} onChange={e => { setCategory(e.target.value); setPage(0); }}>
                <option value="">All categories</option>
                {categories.map(c => <option key={c}>{c}</option>)}
              </select>
              <label className="inv-sort"><ArrowDownUp/>
                <select aria-label="Sort products" value={sort} onChange={e => { setSort(e.target.value); setPage(0); }}>
                  <option value="default">Sort by</option>
                  <option value="name">Name A–Z</option>
                  <option value="stock">Lowest stock</option>
                  <option value="price">Highest price</option>
                </select>
              </label>
            </div>
            {(filter !== "all" || category || query) && <div className="inv-results" role="status">
              {results.length} of {items.length} products
              <button onClick={resetFilters}>Clear filters</button>
            </div>}
            {results.length ? <>
              <div className={canViewProfit ? "inv-list with-profit" : "inv-list"}>
                <div className="inv-line inv-labels" aria-hidden="true">
                  <span>Product</span><span>Supplier</span><span>Selling price</span>
                  {canViewProfit && <span>Profit / unit</span>}
                  <span>Stock</span><span>Status</span><span>Actions</span>
                </div>
                {results.slice(start, start + pageSize).map(item => (
                  <StockRow key={item.id} {...{item, canViewProfit, deleteItem, openEditProduct, setSelectedReorderItem}}
                    open={expanded === item.id} toggle={() => setExpanded(expanded === item.id ? null : item.id)} />
                ))}
              </div>
              <footer className="inv-pager">
                <span>{start + 1}–{Math.min(start + pageSize, results.length)} of {results.length} products</span>
                {results.length > pageSize && <div>
                  <button disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>Previous</button>
                  <button disabled={start + pageSize >= results.length} onClick={() => setPage(currentPage + 1)}>Next</button>
                </div>}
              </footer>
            </> : <div className="inv-empty">
              <Package size={32}/>
              <h3>{items.length ? "No matching products" : "Add your first product"}</h3>
              {items.length ? <button onClick={resetFilters}>Show all products</button> :
                <div className="inv-actions"><button onClick={openAddProduct}>Add product</button>
                  <button onClick={handleLoadSampleProducts}>Load sample products</button></div>}
            </div>}
          </section>
        </>}
        {suppliers.length > 0 && <details className="inv-suppliers">
          <summary>Approved suppliers ({suppliers.length})</summary>
          <button onClick={() => openAgentWithPrompt("Show all suppliers and contacts")}>Ask agent about suppliers</button>
          <div>{suppliers.map(s => <article key={s.id}><strong>{s.name}</strong>
            <small>{s.contactPerson}</small><small>{[s.email, s.phone].filter(Boolean).join(" · ")}</small>
            <small>{s.paymentTerms}</small></article>)}</div>
        </details>}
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

      {addModalOpen && <ProductDialog editing={editingItem} values={newItemForm} setValues={setNewItemForm}
        onClose={() => setAddModalOpen(false)} canViewProfit={canViewProfit} saving={saving} error={saveError}
        onSubmit={async e => {
          setSaving(true);
          setSaveError("");
          try { await handleAddProductSubmit(e); }
          finally { setSaving(false); }
        }} />}
    </main>
  );
}
