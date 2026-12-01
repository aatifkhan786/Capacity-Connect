/* Capacity Connect — small progressive-enhancement scripts */
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function icons() { if (window.lucide) window.lucide.createIcons(); }
  icons();

  // ---- Theme toggle ----
  $$("[data-theme-toggle]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("cc-theme", next); } catch (e) { /* storage unavailable */ }
      document.dispatchEvent(new CustomEvent("themechange"));
    })
  );

  // ---- Mobile sidebar ----
  const sidebar = $("#sidebar");
  const backdrop = $("#backdrop");
  const toggleSidebar = (open) => {
    if (!sidebar) return;
    sidebar.classList.toggle("open", open);
    backdrop && backdrop.classList.toggle("show", open);
  };
  $$("[data-menu]").forEach((b) => b.addEventListener("click", () => toggleSidebar(!sidebar.classList.contains("open"))));
  backdrop && backdrop.addEventListener("click", () => toggleSidebar(false));

  // ---- Learner top-navbar mobile menu + profile dropdown ----
  const lnav = $("#learner-nav");
  $$("[data-learner-menu]").forEach((b) =>
    b.addEventListener("click", () => lnav && lnav.classList.toggle("open"))
  );
  const pMenu = $("[data-profile-menu]");
  const pBtn = $("[data-profile-trigger]");
  if (pMenu && pBtn) {
    const setOpen = (open) => {
      pMenu.classList.toggle("open", open);
      pBtn.setAttribute("aria-expanded", open ? "true" : "false");
    };
    pBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setOpen(!pMenu.classList.contains("open"));
    });
    document.addEventListener("click", (e) => {
      if (!pMenu.contains(e.target)) setOpen(false);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") setOpen(false);
    });
  }

  // ---- Toasts ----
  $$(".toast").forEach((t, i) => {
    const ms = 5000 + i * 800;
    t.style.setProperty("--toast-ms", ms + "ms");
    const close = () => { t.classList.add("hide"); setTimeout(() => t.remove(), 300); };
    $(".close", t) && $(".close", t).addEventListener("click", close);
    setTimeout(close, ms);
  });

  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- Scroll reveal with stagger ----
  if ("IntersectionObserver" in window && !reduceMotion) {
    const targets = $$(".content .grid > *, .content .layout-main > * > .card, .content .layout-main > .card, .content > .card, .section .card, .podium-item, .post-card, .announce");
    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("revealed");
        entry.target.classList.remove("will-reveal");
        io.unobserve(entry.target);
      });
    }, { threshold: 0.08, rootMargin: "0px 0px -30px 0px" });
    targets.forEach((el) => {
      const siblings = el.parentElement ? Array.from(el.parentElement.children) : [];
      el.style.setProperty("--d", Math.min(siblings.indexOf(el), 8) * 60 + "ms");
      el.classList.add("will-reveal");
      io.observe(el);
    });
    // Drop the reveal classes afterwards so each component's own hover transitions apply again
    document.addEventListener("transitionend", (e) => {
      if (e.propertyName === "opacity" && e.target.classList && e.target.classList.contains("revealed")) {
        e.target.classList.remove("revealed");
        e.target.style.removeProperty("--d");
      }
    });
  }

  // ---- Count-up numbers ----
  if (!reduceMotion) {
    $$(".stat-value, .hero-stats .v, .pts").forEach((el) => {
      const m = el.textContent.trim().match(/^(\d+)(.*)$/);
      if (!m || el.children.length) return;
      const target = parseInt(m[1], 10), suffix = m[2];
      if (target < 2) return;
      const start = performance.now(), dur = 900;
      const step = (now) => {
        const t = Math.min((now - start) / dur, 1);
        el.textContent = Math.round(target * (1 - Math.pow(1 - t, 3))) + suffix;
        if (t < 1) requestAnimationFrame(step);
      };
      el.textContent = "0" + suffix;
      requestAnimationFrame(step);
    });
  }

  // ---- Animate progress bars from zero ----
  if (!reduceMotion) {
    const bars = $$(".progress > span");
    bars.forEach((b) => { b.dataset.w = b.style.width; b.style.width = "0"; });
    requestAnimationFrame(() => setTimeout(() => bars.forEach((b) => { b.style.width = b.dataset.w; }), 80));
  }

  // ---- Top bar shadow + back to top ----
  const topbar = $(".topbar");
  const toTop = document.createElement("button");
  toTop.className = "to-top";
  toTop.setAttribute("aria-label", "Back to top");
  toTop.innerHTML = '<i data-lucide="arrow-up"></i>';
  document.body.appendChild(toTop);
  toTop.addEventListener("click", () => window.scrollTo({ top: 0, behavior: reduceMotion ? "auto" : "smooth" }));
  const onScroll = () => {
    const y = window.scrollY;
    topbar && topbar.classList.toggle("scrolled", y > 8);
    toTop.classList.toggle("show", y > 500);
  };
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  // ---- Navigation progress bar ----
  const navBar = document.createElement("div");
  navBar.className = "nav-progress";
  document.body.appendChild(navBar);
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    const href = a.getAttribute("href");
    if (!href || href.startsWith("#") || a.target === "_blank" || a.hasAttribute("download") || a.origin !== location.origin) return;
    document.body.classList.add("is-navigating");
  });
  window.addEventListener("pageshow", () => document.body.classList.remove("is-navigating"));

  // ---- Loading state on form submit ----
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const form = e.target;
    if (form.matches("[data-like], [data-bookmark], [data-ai-advisor], #notif-compose-form, [data-notif-delete]")) return;
    const btn = e.submitter || $("button:not([type=button])", form);
    if (!btn || btn.classList.contains("icon-btn-dark") || form.method.toLowerCase() === "get") return;
    setTimeout(() => btn.classList.add("is-loading"), 0);
    document.body.classList.add("is-navigating");
  });

  // ---- Keyboard: "/" focuses search ----
  const search = $(".search-box input");
  if (search) {
    const kbd = document.createElement("span");
    kbd.className = "kbd";
    kbd.textContent = "/";
    search.after(kbd);
    document.addEventListener("keydown", (e) => {
      if (e.key === "/" && !/input|textarea|select/i.test(document.activeElement.tagName)) {
        e.preventDefault();
        search.focus();
      }
    });
  }
  icons();

  // ---- Confirm dangerous actions ----
  $$("form[data-confirm]").forEach((f) =>
    f.addEventListener("submit", (e) => { if (!confirm(f.dataset.confirm)) e.preventDefault(); })
  );

  // ---- Tabs ----
  $$("[data-tabs]").forEach((group) => {
    const tabs = $$(".tab", group);
    tabs.forEach((tab) =>
      tab.addEventListener("click", () => {
        tabs.forEach((t) => t.classList.toggle("active", t === tab));
        $$(`[data-tab-panel="${group.dataset.tabs}"]`).forEach((p) =>
          p.classList.toggle("active", p.id === tab.dataset.target)
        );
      })
    );
  });

  // ---- Auto-submit filters ----
  $$("[data-autosubmit]").forEach((el) => el.addEventListener("change", () => el.form.submit()));

  // ---- Demo login buttons ----
  $$("[data-demo-user]").forEach((b) =>
    b.addEventListener("click", () => {
      $("#id_username").value = b.dataset.demoUser;
      $("#id_password").value = b.dataset.demoPass;
      $("#id_username").form.submit();
    })
  );

  // ---- 21st.dev Portal Parallax + Hover Glow + Password Eye Toggle ----
  const portal = $("#floo-portal");
  if (portal) {
    if (!reduceMotion) {
      let px = 0, py = 0, tx = 0, ty = 0;
      window.addEventListener("pointermove", (e) => {
        tx = (e.clientX / window.innerWidth) * 2 - 1;
        ty = (e.clientY / window.innerHeight) * 2 - 1;
      }, { passive: true });
      const loop = () => {
        px += (tx - px) * 0.05;
        py += (ty - py) * 0.05;
        portal.style.setProperty("--tx", `${px * -14}px`);
        portal.style.setProperty("--ty", `${py * -10}px`);
        requestAnimationFrame(loop);
      };
      requestAnimationFrame(loop);
    }
    $$(".floo-primary, .trainer-card", portal).forEach((el) => {
      el.addEventListener("pointerenter", () => portal.classList.add("is-hovering"));
      el.addEventListener("pointerleave", () => portal.classList.remove("is-hovering"));
    });
    $$("[data-pw-toggle]", portal).forEach((btn) =>
      btn.addEventListener("click", () => {
        const input = btn.parentElement && $("input", btn.parentElement);
        if (!input) return;
        input.type = input.type === "password" ? "text" : "password";
        btn.setAttribute("aria-pressed", input.type === "text" ? "true" : "false");
      })
    );
  }

  // ---- Home page interactive role preview tabs ----
  const preview = $("[data-home-preview]");
  if (preview) {
    const tabs = $$("[data-ptab]", preview);
    const panels = $$("[data-ppanel]", preview);
    tabs.forEach((tab) =>
      tab.addEventListener("click", () => {
        const key = tab.dataset.ptab;
        tabs.forEach((t) => {
          const on = t === tab;
          t.classList.toggle("active", on);
          t.setAttribute("aria-selected", on ? "true" : "false");
        });
        panels.forEach((p) => p.classList.toggle("active", p.dataset.ppanel === key));
      })
    );
  }

  // ---- Upvote / Like button (AJAX for posts & comments) ----
  $$("[data-like]").forEach((form) =>
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("button", form);
      try {
        const res = await fetch(form.action, {
          method: "POST",
          headers: { "X-CSRFToken": form.csrfmiddlewaretoken.value, "X-Requested-With": "fetch" },
        });
        const data = await res.json();
        btn.classList.toggle("liked", data.liked);
        $("[data-like-count]", form).textContent = data.count;
      } catch (err) { form.submit(); }
    })
  );

  // ---- Save / Bookmark post (AJAX) ----
  $$("[data-bookmark]").forEach((form) =>
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("button", form);
      const lbl = $("[data-save-label]", form);
      try {
        const res = await fetch(form.action, {
          method: "POST",
          headers: { "X-CSRFToken": form.csrfmiddlewaretoken.value, "X-Requested-With": "fetch" },
        });
        const data = await res.json();
        btn.classList.toggle("saved", !!data.saved);
        if (lbl) lbl.textContent = data.saved ? "Saved" : "Save";
      } catch (err) { form.submit(); }
    })
  );

  // ---- Share dropdown menu (Copy link + Share on WhatsApp) ----
  const closeAllShares = () => {
    $$("[data-share-menu]").forEach((wrap) => {
      const dd = $(".kh-share-dropdown", wrap);
      const btn = $("[data-share-toggle]", wrap);
      if (dd) dd.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
    });
  };
  $$("[data-share-menu]").forEach((wrap) => {
    const btn = $("[data-share-toggle]", wrap);
    const dd = $(".kh-share-dropdown", wrap);
    if (!btn || !dd) return;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = dd.hidden;
      closeAllShares();
      dd.hidden = !willOpen;
      btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-share-menu]")) closeAllShares();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeAllShares();
  });

  // ---- Copy direct share link ----
  $$("[data-copy-link]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const url = btn.dataset.copyLink;
      const span = $("span", btn) || btn;
      const prev = span.textContent;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(url);
        } else {
          const tmp = document.createElement("input");
          tmp.value = url;
          document.body.appendChild(tmp);
          tmp.select();
          document.execCommand("copy");
          tmp.remove();
        }
        span.textContent = "Copied!";
        btn.classList.add("copied");
        setTimeout(() => { span.textContent = prev; btn.classList.remove("copied"); closeAllShares(); }, 1200);
      } catch (err) { /* clipboard blocked */ }
    })
  );

  // ---- Optional image upload preview ----

  $$("[data-image-input], form[data-post-editor] input[type=file]").forEach((input) => {
    const scope = input.closest("form") || document;
    const wrap = $("[data-image-preview]", scope);
    const img = wrap && $("img", wrap);
    const clear = wrap && $("[data-image-clear]", wrap);
    if (!wrap || !img) return;
    input.addEventListener("change", () => {
      const file = input.files && input.files[0];
      if (!file) { wrap.hidden = true; img.src = ""; return; }
      const url = URL.createObjectURL(file);
      img.src = url;
      wrap.hidden = false;
    });
    clear && clear.addEventListener("click", () => {
      input.value = "";
      wrap.hidden = true;
      img.src = "";
    });
  });

  // ---- Inline nested reply toggle on comments ----
  $$("[data-reply-toggle]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const form = document.getElementById(btn.dataset.replyToggle);
      if (!form) return;
      form.hidden = !form.hidden;
      if (!form.hidden) { const ta = $("textarea", form); ta && ta.focus(); }
    })
  );
  $$("[data-reply-close]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const form = document.getElementById(btn.dataset.replyClose);
      if (form) form.hidden = true;
    })
  );

  // ---- Screenshot Lightbox ----
  const lb = $("#kh-lightbox");
  if (lb) {
    const lbImg = $("img", lb);
    const closeLb = () => { lb.hidden = true; lbImg.src = ""; };
    $$("[data-lightbox-src]").forEach((el) =>
      el.addEventListener("click", () => { lbImg.src = el.dataset.lightboxSrc; lb.hidden = false; })
    );
    $(".kh-lightbox-close", lb)?.addEventListener("click", closeLb);
    lb.addEventListener("click", (e) => { if (e.target === lb) closeLb(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !lb.hidden) closeLb(); });
  }

  // ---- Quiz: answered tracker + countdown timer ----
  const quiz = $("#quiz-form");
  if (quiz) {
    const update = () => {
      let answered = 0;
      $$(".question", quiz).forEach((q, i) => {
        const done = !!$("input:checked", q);
        answered += done;
        const dot = $(`[data-dot="${i}"]`);
        dot && dot.classList.toggle("answered", done);
      });
      const counter = $("#answered-count");
      if (counter) counter.textContent = answered;
    };
    quiz.addEventListener("change", update);
    update();

    let submitted = false;
    quiz.addEventListener("submit", (e) => {
      const total = $$(".question", quiz).length;
      const answered = $$(".question", quiz).filter((q) => $("input:checked", q)).length;
      if (!submitted && answered < total && !confirm(`You answered ${answered} of ${total} questions. Submit anyway?`)) {
        e.preventDefault();
        return;
      }
      submitted = true;
      window.onbeforeunload = null;
    });
    window.onbeforeunload = () => (submitted ? undefined : "Your answers will be lost.");

    const timer = $("#timer");
    let remaining = parseInt(quiz.dataset.timeLimit || "0", 10);
    if (timer && remaining > 0) {
      const tick = () => {
        const m = Math.floor(remaining / 60), s = remaining % 60;
        $("span", timer).textContent = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
        timer.classList.toggle("low", remaining <= 60);
        if (remaining <= 0) {
          submitted = true;
          window.onbeforeunload = null;
          quiz.submit();
          return;
        }
        remaining -= 1;
        setTimeout(tick, 1000);
      };
      tick();
    }
  }

  // ---- Charts (Chart.js) ----
  window.ccChart = function (id, config) {
    const el = document.getElementById(id);
    if (!el || !window.Chart) return;
    const css = getComputedStyle(document.documentElement);
    const color = (v) => css.getPropertyValue(v).trim();
    Chart.defaults.font.family = color("--font") || "sans-serif";
    Chart.defaults.color = color("--muted");
    Chart.defaults.borderColor = color("--border");
    Chart.defaults.plugins.legend.labels.usePointStyle = true;
    Chart.defaults.plugins.legend.labels.boxWidth = 8;
    const chart = new Chart(el, Object.assign({ options: {} }, config));
    document.addEventListener("themechange", () => {
      chart.destroy();
      window.ccChart(id, config);
    }, { once: true });
    return chart;
  };

  // ---- Right-Side Notification Drawer + Live Trainer Broadcast ----
  const drawer = $("#notif-drawer");
  const nBackdrop = $("#notif-backdrop");
  if (drawer && nBackdrop) {
    const closeBtn = $("#notif-close");
    const listEl = $("#notif-list");
    const feedUrl = drawer.dataset.feedUrl;
    const dotEls = $$("[data-notif-dot]");
    const seenKey = "cc-notif-seen-ts";
    let currentLatestTs = parseInt(drawer.dataset.latestTs || "0", 10);

    const updateDot = (latestTs) => {
      let seenTs = 0;
      try { seenTs = parseInt(localStorage.getItem(seenKey) || "0", 10); } catch (e) {}
      const hasUnread = latestTs > seenTs;
      dotEls.forEach((d) => { d.style.display = hasUnread ? "" : "none"; });
    };
    const markSeen = (ts) => {
      try { localStorage.setItem(seenKey, String(ts || currentLatestTs)); } catch (e) {}
      updateDot(0);
    };
    updateDot(currentLatestTs);

    const escapeH = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const badgeCls = (p) => (p === "urgent" ? "badge-danger" : p === "important" ? "badge-warning" : "badge-primary");

    const renderList = (items) => {
      if (!listEl) return;
      if (!items || !items.length) {
        listEl.innerHTML = '<div class="notif-empty"><p class="mb-0">No notifications yet. Updates from trainers will appear here.</p></div>';
        return;
      }
      const csrfInput = $("#notif-compose-form input[name=csrfmiddlewaretoken]") || $("input[name=csrfmiddlewaretoken]");
      const csrfVal = csrfInput ? csrfInput.value : "";
      listEl.innerHTML = items.map((n) => `
        <article class="notif-item ${escapeH(n.priority)}">
          <div class="notif-item-top">
            <span class="badge ${badgeCls(n.priority)}">${escapeH(n.priority_label)}</span>
            <span class="muted tiny">${escapeH(n.created_display)}</span>
            ${n.can_delete ? `<form method="post" action="${escapeH(n.delete_url)}" data-notif-delete class="inline-form" style="margin-left:auto"><input type="hidden" name="csrfmiddlewaretoken" value="${escapeH(csrfVal)}"><button type="submit" class="notif-del-btn" title="Remove notification" aria-label="Remove">&times;</button></form>` : ""}
          </div>
          <h4>${escapeH(n.title)}</h4>
          <p>${escapeH(n.body).replace(/\n/g, "<br>")}</p>
          <div class="notif-sender">
            <span class="avatar sm" style="background:${escapeH(n.author_color)};width:22px;height:22px;font-size:.62rem">${escapeH(n.author_initials)}</span>
            <span>${escapeH(n.author_name)}</span>
          </div>
        </article>
      `).join("");
    };

    const refreshFeed = async (alsoMarkSeen = false) => {
      if (!feedUrl) return;
      try {
        const res = await fetch(feedUrl, { headers: { "X-Requested-With": "fetch" } });
        if (!res.ok) return;
        const data = await res.json();
        currentLatestTs = data.latest_ts || currentLatestTs;
        renderList(data.notifications);
        if (alsoMarkSeen || !drawer.hidden) {
          markSeen(currentLatestTs);
        } else {
          updateDot(currentLatestTs);
        }
      } catch (err) {}
    };

    const setDrawer = (open) => {
      drawer.hidden = !open;
      nBackdrop.hidden = !open;
      drawer.setAttribute("aria-hidden", open ? "false" : "true");
      $$("[data-notif-trigger]").forEach((t) => t.setAttribute("aria-expanded", open ? "true" : "false"));
      requestAnimationFrame(() => {
        drawer.classList.toggle("open", open);
        nBackdrop.classList.toggle("open", open);
      });
      if (open) {
        markSeen(currentLatestTs);
        refreshFeed(true);
      }
    };

    $$("[data-notif-trigger]").forEach((btn) =>
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        setDrawer(drawer.hidden || !drawer.classList.contains("open"));
      })
    );
    closeBtn && closeBtn.addEventListener("click", () => setDrawer(false));
    nBackdrop.addEventListener("click", () => setDrawer(false));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !drawer.hidden) setDrawer(false);
    });

    // Trainer broadcast form inside right sidebar
    const cToggle = $("#notif-compose-toggle");
    const cForm = $("#notif-compose-form");
    const cCancel = $("#notif-compose-cancel");
    const cMsg = $("#notif-compose-msg");
    if (cToggle && cForm) {
      cToggle.addEventListener("click", () => { cToggle.hidden = true; cForm.hidden = false; $("input[name=title]", cForm)?.focus(); });
      cCancel && cCancel.addEventListener("click", () => { cForm.hidden = true; cToggle.hidden = false; if (cMsg) cMsg.textContent = ""; });
      cForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (cMsg) cMsg.textContent = "Sending…";
        try {
          const res = await fetch(cForm.action, {
            method: "POST",
            headers: { "X-Requested-With": "fetch" },
            body: new FormData(cForm),
          });
          const data = await res.json();
          if (res.ok && data.ok) {
            cForm.reset();
            cForm.hidden = true;
            cToggle.hidden = false;
            if (cMsg) cMsg.textContent = "";
            await refreshFeed(true);
          } else if (cMsg) {
            cMsg.innerHTML = `<span class="bad">${escapeH(data.error || "Could not send notification.")}</span>`;
          }
        } catch (err) { cForm.submit(); }
      });
    }

    // Delete notification from drawer via AJAX
    listEl && listEl.addEventListener("submit", async (e) => {
      const f = e.target.closest("form[data-notif-delete]");
      if (!f) return;
      e.preventDefault();
      try {
        const res = await fetch(f.action, {
          method: "POST",
          headers: { "X-Requested-With": "fetch" },
          body: new FormData(f),
        });
        if (res.ok) await refreshFeed(true);
      } catch (err) { f.submit(); }
    });

    // Background check every 30s so trainer broadcasts light up on all active learner screens
    setInterval(() => { if (!document.hidden) refreshFeed(false); }, 30000);
  }
})();
