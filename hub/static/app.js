// 최소한의 화면 보조: 글자 수, 채널 기본값 채우기, 빠른 예약 버튼, 확인 시트, 두 번 누르기 막기, 진행률 폴링
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var enc = new TextEncoder();

  // 글자 수 표시
  function counter(input, out, measure, max, soft) {
    function upd() {
      var n = measure(input.value);
      out.textContent = n.toLocaleString("ko-KR") + " / " + max.toLocaleString("ko-KR");
      out.classList.toggle("over", n > max);
      out.classList.toggle("soft", !!soft && n > soft && n <= max);
    }
    input.addEventListener("input", upd); upd();
    return upd;
  }
  var title = $("#f-title"), desc = $("#f-desc"), tags = $("#f-tags");
  var updTags = function () {};
  if (title) counter(title, $("#c-title"), function (v) { return Array.from(v).length; }, 100, 60);
  if (desc) counter(desc, $("#c-desc"), function (v) { return enc.encode(v).length; }, 5000);
  function tagList(v) { return v.split(",").map(function (t) { return t.trim(); }).filter(Boolean); }
  if (tags) {
    var chips = $("#tag-chips");
    var upd = counter(tags, $("#c-tags"), function (v) { var l = tagList(v); return l.join(",").length; }, 500);
    updTags = function () {
      upd();
      chips.textContent = "";
      tagList(tags.value).forEach(function (t) { var s = document.createElement("span"); s.textContent = t; chips.appendChild(s); });
    };
    tags.addEventListener("input", updTags); updTags();
  }

  var form = $("#edit-form");
  if (form) {
    var chData = {}, qslot = {};
    try { chData = JSON.parse(form.dataset.channels || "{}"); } catch (e) {}
    try { qslot = JSON.parse(form.dataset.qslot || "{}"); } catch (e) {}
    var ext = function () { return $$('[form="' + form.id + '"]'); };   // 결정 줄 버튼은 폼 밖(form= 속성)
    // 사용자가 손댄 칸은 채널을 바꿔도 안 덮음
    [desc, tags].forEach(function (el) { if (el) el.addEventListener("input", function () { el.dataset.dirty = "1"; }); });
    var quick = $("#quick"), perCh = {};
    try { perCh = JSON.parse(quick.dataset.perChannel || "{}"); } catch (e) {}
    var at = $("#f-at"), fold = $("#when-fold"), go = $("#accept"), goSub = $("#go-sub");
    var isPending = form.dataset.state === "pending";
    function chosen() { var c = $('input[name="channel"]:checked', form); return c ? c.value : ""; }
    function isNow() { return ($('input[name="mode"]:checked', form) || {}).value === "now"; }
    function fmtLocal(v) {
      var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(v || "");
      return m ? (+m[2]) + "/" + (+m[3]) + " " + m[4] + ":" + m[5] : "";
    }
    // 큰 버튼: 누르면 무엇이 일어나는지(언제·어느 채널) 그대로 적음
    function updGo() {
      if (!go || !isPending) return;
      var ch = chosen(), name = chData[ch] ? " · " + chData[ch].title : " · 채널 미선택";
      var custom = fold && fold.open;
      go.value = custom ? "accept" : "queue";
      var what = custom ? (isNow() ? "바로 공개" : (fmtLocal(at.value) ? "예약 " + fmtLocal(at.value) : "예약 시각 미입력"))
                        : "줄 다음 빈 시간 " + (qslot[ch] || "");
      if (goSub) goSub.textContent = what + name;
      var qb = $("#q-btn"); if (qb) qb.hidden = !custom;
    }
    $$('input[name="channel"]', form).forEach(function (r) {
      r.addEventListener("change", function () {
        // 채널마다 다른 고정 값·인스타 체크 (숨긴 체크는 꺼서 같이 안 보내짐)
        $$("[data-for-ch]", form).forEach(function (el) {
          var on = el.dataset.forCh === r.value; el.hidden = !on;
          var cb = $('input[type="checkbox"]', el); if (cb) { cb.disabled = !on; if (on) cb.checked = true; }
        });
        var an = $(".auto-note"); if (an) an.hidden = true;
        var d = chData[r.value];
        if (d) {
          if (desc && !desc.dataset.dirty) { desc.value = d.desc; desc.dispatchEvent(new Event("input")); delete desc.dataset.dirty; }
          if (tags && !tags.dataset.dirty) { tags.value = d.tags; updTags(); }
        }
        $("#quick-ch").dataset.at = perCh[r.value] || "";
        if (at && !at.dataset.touched && perCh[r.value]) at.value = perCh[r.value];
        updGo();
      });
    });

    function modeUpd() { $("#when").classList.toggle("off", isNow()); quick.classList.toggle("off", isNow()); updGo(); }
    $$('input[name="mode"]', form).forEach(function (r) { r.addEventListener("change", modeUpd); }); modeUpd();
    if (fold) fold.addEventListener("toggle", updGo);
    $$("button[data-at]", quick).forEach(function (b) {
      b.addEventListener("click", function () {
        if (!b.dataset.at) { at.focus(); return; }
        at.value = b.dataset.at; at.dataset.touched = "1";
        $$("button", quick).forEach(function (x) { x.classList.toggle("picked", x === b); });
        updGo();
      });
    });
    at && at.addEventListener("input", function () { at.dataset.touched = "1"; $$("button", quick).forEach(function (x) { x.classList.remove("picked"); }); updGo(); });
    updGo();

    var sheet = $("#sheet"), sending = false;
    function lock(btn, text) {
      sending = true; form.dataset.sending = "1";
      $$("button", form).concat(ext()).forEach(function (b) { if (b.tagName === "BUTTON") b.disabled = true; });
      if (btn) { btn.classList.add("is-busy"); if (text) { var l = $(".go-l", btn); (l || btn).textContent = text; } }
    }
    function send(action, btn, text, extra) {
      var add = function (n, v) { var h = document.createElement("input"); h.type = "hidden"; h.name = n; h.value = v; form.appendChild(h); };
      add("action", action);
      if (extra) Object.keys(extra).forEach(function (k) { add(k, extra[k]); });
      lock(btn, text);
      form.submit();
    }
    // 거절: 사유 시트, 사유 하나 누르면 바로 거절
    var rsheet = $("#reject-sheet");
    if (rsheet) $("#rj-cancel").addEventListener("click", function () { rsheet.close(); });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (sending) return;
      var btn = e.submitter, action = btn ? btn.value : "save";
      if (btn && btn.name !== "action") action = "save";
      if (action === "reject" && rsheet) {
        if (btn && btn.dataset.reason) { rsheet.close(); send("reject", btn, "거절하는 중", { reasons: btn.dataset.reason }); return; }
        if (rsheet.showModal) { rsheet.showModal(); return; }
      }
      if (action === "accept" && isNow() && sheet && sheet.showModal) {   // 바로 공개만 한 번 더 묻기
        var ch = chosen();
        $("#sheet-h").textContent = (chData[ch] ? chData[ch].title : "채널 미선택") + "에 바로 공개";
        $("#sheet-t").textContent = title ? title.value : "";
        sheet.returnValue = "";
        sheet.showModal();
        sheet.addEventListener("close", function onClose() {
          sheet.removeEventListener("close", onClose);
          if (sheet.returnValue === "ok") send(action, btn, "올리는 중");
        });
        return;
      }
      send(action, btn, { accept: "올리는 중", queue: "줄에 넣는 중", retry: "올리는 중", reject: "거절하는 중" }[action] || "저장하는 중");
    });
  }

  var redoForm = $("#redo-form");
  if (redoForm) redoForm.addEventListener("submit", function (e) {
    if (!$('input[name="cut"]:checked', redoForm)) { e.preventDefault(); e.stopImmediatePropagation(); alert("다시 뽑을 컷을 하나 이상 고르세요"); }
  });


  // 다른 폼(보관함·설정): 두 번 누르기 막기
  $$("form").forEach(function (f) {
    if (f === form || f.method === "dialog") return;
    f.addEventListener("submit", function (e) {
      var b = e.submitter;
      if (f.dataset.sent) { e.preventDefault(); return; }
      f.dataset.sent = "1";
      if (b && b.name) { var h = document.createElement("input"); h.type = "hidden"; h.name = b.name; h.value = b.value; f.appendChild(h); }
      setTimeout(function () { $$("button", f).forEach(function (x) { x.disabled = true; }); }, 0);
    });
  });

  // 컷 목록: 썸네일 누르면 그 장면부터 재생, 사유를 쓰면 체크도 켜짐
  var video = $(".player video");
  $$(".cut-thumb[data-seek]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (!video) return;
      video.currentTime = parseFloat(b.dataset.seek) || 0;
      video.play && video.play().catch(function () {});
      video.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  });
  $$(".cut").forEach(function (li) {
    var chk = $('input[type="checkbox"]', li), why = $(".cut-reason", li);
    function mark() { li.classList.toggle("picked", chk.checked); }
    chk.addEventListener("change", mark);
    why.addEventListener("input", function () { if (why.value.trim() && !chk.checked) { chk.checked = true; mark(); } });
  });
  // 진행률 폴링
  var card = $(".progress-card[data-poll]");
  if (card && card.dataset.poll) {
    var first = card.dataset.state;
    var tick = function () {
      fetch(card.dataset.poll, { credentials: "same-origin", cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d.state !== first && d.state !== "uploading" && d.state !== "approved") { location.reload(); return; }
          if (d.state !== first) { first = d.state; }
          var p = $("#prog"); if (p) p.value = d.pct;
          var t = $("#prog-pct"); if (t) t.textContent = d.pct + "%";
          var n = $("#prog-note"); if (n) n.textContent = d.error || (d.state === "uploading" ? "올리는 중" : "워커가 집기를 기다리는 중");
          setTimeout(tick, 1500);
        })
        .catch(function () { setTimeout(tick, 5000); });
    };
    setTimeout(tick, 1000);
  }

  var err = $("#errors"); if (err) err.focus();

  // 검수 화면: 고친 내용 자동 임시 저장(입력 멈추고 1.2초 뒤). nonce 를 안 쓰는 /draft 로 보냄
  if (form) {
    var asEl = $("#autosave"), asTimer = null, dirty = false;
    var skip = { reasons: 1, memo: 1, near_ok: 1, ig: 1 };
    var saveDraft = function () {
      if (!dirty || form.dataset.sending) return;
      dirty = false;
      var fd = new FormData(form);
      ["nonce", "flow", "suggested_at"].forEach(function (k) { fd.delete(k); });
      if (asEl) asEl.textContent = "저장하는 중…";
      fetch(form.getAttribute("action") + "/draft", { method: "POST", body: fd, credentials: "same-origin" })
        .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); })
        .then(function (x) { if (asEl) asEl.textContent = x[0] ? "자동 저장됨 " + x[1].at : "저장 안 됨: " + (x[1].error || "오류"); })
        .catch(function () { if (asEl) asEl.textContent = "저장 안 됨: 연결 끊김"; dirty = true; });
    };
    var onEdit = function (e) {
      if (!e.target.name || skip[e.target.name]) return;
      dirty = true; clearTimeout(asTimer); asTimer = setTimeout(saveDraft, 1200);
    };
    form.addEventListener("input", onEdit);
    form.addEventListener("change", onEdit);
    form.addEventListener("submit", function () { clearTimeout(asTimer); });
  }

  // 되돌리기 쉬운 건 확인 대신 토스트, 되돌리기 어려운 것(멈추기·여러 편 거절)만 한 번 묻기
  $$("button[data-confirm]").forEach(function (b) {
    b.addEventListener("click", function (e) { if (!window.confirm(b.dataset.confirm)) { e.preventDefault(); e.stopImmediatePropagation(); } });
  });
  $$(".toast-form[data-expire]").forEach(function (f) {   // 만들기 요청 [취소]는 10초 동안만
    setTimeout(function () { f.hidden = true; }, (parseInt(f.dataset.expire, 10) || 10) * 1000);
  });

  // 검수 목록: 여러 편 골라 한꺼번에
  var bulk = $("#bulk-form");
  if (bulk) {
    var boxes = $$('input[name="ids"]'), all = $("#bulk-all"), bn = $("#bulk-n");
    var updBulk = function () {
      var k = boxes.filter(function (b) { return b.checked; }).length;
      $$("button", bulk).forEach(function (b) { b.disabled = !k; });
      bn.textContent = k ? k + "편 고름" : "여러 편을 골라 한꺼번에 처리";
      all.checked = k === boxes.length; all.indeterminate = k > 0 && k < boxes.length;
      boxes.forEach(function (b) { b.closest(".card").classList.toggle("is-sel", b.checked); });
    };
    boxes.forEach(function (b) { b.addEventListener("change", updBulk); });
    all.addEventListener("change", function () { boxes.forEach(function (b) { b.checked = all.checked; }); updBulk(); });
    updBulk();
  }

  // 썸네일 위에 마우스를 올리면 미리보기 재생(마우스 있는 화면만)
  if (window.matchMedia && matchMedia("(hover: hover) and (pointer: fine)").matches) {
    $$(".thumb[data-preview]").forEach(function (t) {
      var v = null, timer = null;
      t.addEventListener("mouseenter", function () {
        timer = setTimeout(function () {
          v = document.createElement("video");
          v.src = t.dataset.preview; v.muted = true; v.loop = true; v.playsInline = true; v.autoplay = true;
          v.className = "thumb-vid"; t.appendChild(v);
          if (v.play) v.play().catch(function () {});
        }, 250);
      });
      t.addEventListener("mouseleave", function () {
        clearTimeout(timer);
        if (v) { v.pause(); t.removeChild(v); v = null; }
      });
    });
  }

  // 일정: 줄에 있는 편을 끌어서 순서 바꾸기(같은 채널 안). 기존 ↑↓ 요청을 칸 수만큼 차례로 보냄
  $$(".tl").forEach(function (tl) {
    var csrf = tl.dataset.csrf, drag = null;
    var rows = function () { return $$(".tl-row.is-queued", tl); };
    rows().forEach(function (r) {
      r.addEventListener("dragstart", function (e) { drag = r; r.classList.add("is-drag"); e.dataTransfer.effectAllowed = "move"; try { e.dataTransfer.setData("text/plain", r.dataset.id); } catch (x) {} });
      r.addEventListener("dragend", function () { r.classList.toggle("is-drag", false); $$(".drop-at", tl).forEach(function (x) { x.classList.toggle("drop-at", false); }); });
      r.addEventListener("dragover", function (e) { if (drag && drag !== r) { e.preventDefault(); r.classList.add("drop-at"); } });
      r.addEventListener("dragleave", function () { r.classList.toggle("drop-at", false); });
      r.addEventListener("drop", function (e) {
        e.preventDefault();
        if (!drag || drag === r) return;
        var list = rows(), from = list.indexOf(drag), to = list.indexOf(r), id = drag.dataset.id;
        var steps = Math.abs(to - from), act = to < from ? "up" : "down";
        tl.classList.add("is-busy");
        var step = function (left) {
          if (!left) { location.href = "/schedule?m=q_moved"; return; }
          var fd = new FormData(); fd.append("csrf", csrf); fd.append("id", id); fd.append("action", act);
          fetch("/stock", { method: "POST", body: fd, credentials: "same-origin" }).then(function () { step(left - 1); })
            .catch(function () { location.reload(); });
        };
        step(steps);
      });
    });
  });

  // 홈: 제작·업로드 중이면 20초마다 새로 고침(입력 중이면 미룸)
  var ar = $("#autorefresh");
  if (ar) {
    var wait = (parseInt(ar.dataset.sec, 10) || 20) * 1000;
    var again = function () {
      var a = document.activeElement;
      if (a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) { setTimeout(again, 5000); return; }
      location.reload();
    };
    setTimeout(again, wait);
  }
})();

// 왼쪽 메뉴 접기(넓은 화면). 이 브라우저에만 기억
(function () {
  var b = document.getElementById("side-toggle"); if (!b) return;
  var root = document.documentElement;
  function set(mini) {
    root.classList.toggle("side-mini", mini);
    b.setAttribute("aria-expanded", mini ? "false" : "true");
    b.setAttribute("aria-label", mini ? "메뉴 펼치기" : "메뉴 접기");
  }
  try { set(localStorage.getItem("hub.sideMini") === "1"); } catch (e) {}
  b.addEventListener("click", function () {
    var mini = !root.classList.contains("side-mini"); set(mini);
    try { localStorage.setItem("hub.sideMini", mini ? "1" : "0"); } catch (e) {}
  });
})();

// 틱톡 묶음: 캡션 복사
(function () {
  Array.prototype.forEach.call(document.querySelectorAll("button[data-copy]"), function (b) {
    b.addEventListener("click", function () {
      var el = document.getElementById(b.dataset.copy); if (!el) return;
      var done = function () { var t = b.textContent; b.textContent = "복사함"; setTimeout(function () { b.textContent = t; }, 1500); };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(el.value).then(done, function () { el.select(); });
      else { el.select(); document.execCommand && document.execCommand("copy"); done(); }
    });
  });
})();
