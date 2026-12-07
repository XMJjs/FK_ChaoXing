/* 作业自动答题页面交互（独立页面，CSP 禁止内联脚本，逻辑全部在此文件）。 */
(function () {
  "use strict";

  var app = document.getElementById("homework-app");
  if (!app) {
    return;
  }

  var csrf = app.dataset.csrf || "";
  var jobUrl = app.dataset.jobUrl || "/homework/jobs";
  var rows = document.getElementById("hw-rows");
  var listStatus = document.getElementById("hw-list-status");
  var jobStatus = document.getElementById("hw-job-status");
  var resultBox = document.getElementById("hw-result");
  var logBox = document.getElementById("hw-log");
  var checkAll = document.getElementById("hw-check-all");
  var actionButtons = Array.prototype.slice.call(
    document.querySelectorAll("[data-hw-action]")
  );
  var pollTimer = null;
  var currentJob = null;
  var answerBlocked = app.dataset.enabled === "0";

  function setButtons(enabled) {
    actionButtons.forEach(function (button) {
      if (button.dataset.hwAction === "list") {
        return;
      }
      button.disabled = !enabled || answerBlocked;
    });
  }

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function selectedWorkIds() {
    return Array.prototype.slice
      .call(rows.querySelectorAll('input[name="hw-work"]:checked'))
      .map(function (input) {
        return input.value;
      });
  }

  function renderEmpty(message) {
    rows.innerHTML =
      '<tr><td colspan="5"><div class="empty">' + escapeHtml(message) + "</div></td></tr>";
    setButtons(false);
  }

  function renderList(items) {
    if (!items || !items.length) {
      renderEmpty("登录成功，但这些课程里没有需要作答的作业（已全部提交，或老师还没布置）");
      return;
    }
    var html = items
      .map(function (item) {
        var checked = item.undone ? " checked" : "";
        var disabled = item.undone ? "" : " disabled";
        return (
          "<tr>" +
          '<td class="hw-check"><input type="checkbox" name="hw-work" value="' +
          escapeHtml(item.work_id) +
          '"' +
          checked +
          disabled +
          ' aria-label="选择作业"></td>' +
          "<td>" +
          escapeHtml(item.course_name || item.course_id || "—") +
          "</td>" +
          "<td><strong>" +
          escapeHtml(item.title || "(未命名作业)") +
          '</strong><small class="block mono">#' +
          escapeHtml(item.work_id) +
          "</small></td>" +
          "<td>" +
          escapeHtml(item.deadline || "—") +
          "</td>" +
          "<td>" +
          escapeHtml(item.status || (item.undone ? "未交" : "已交")) +
          "</td>" +
          "</tr>"
        );
      })
      .join("");
    rows.innerHTML = html;
    setButtons(true);
  }

  function renderSummary(payload) {
    if (!payload || !payload.result) {
      resultBox.innerHTML = '<div class="empty">尚无执行结果</div>';
      return;
    }
    var data = payload.result;
    var failed = data.ok === false || Boolean(data.error);
    if (data.action === "list" || Array.isArray(data.items)) {
      if (failed && !(data.items || []).length) {
        // 查询失败（登录失效/网络/端点不可用）不能显示成「没有作业」
        setButtons(false);
        rows.innerHTML =
          '<tr><td colspan="5"><div class="empty">' +
          "作业列表没拉取成功，所以这里还是空的。<br>原因：" +
          escapeHtml(data.error || "未知原因") +
          '<br><a class="btn ghost" href="/settings#account">去填写账号</a>' +
          "</div></td></tr>";
      } else {
        renderList(data.items);
      }
    }
    if (Array.isArray(data.results)) {
      var dry = data.action === "dry-run" || data.dry_run === true;
      var failed = data.ok === false;
      var rowsHtml = data.results
        .map(function (item) {
          var ok = item.ok ? "成功" : "失败";
          var rate =
            typeof item.cover_rate === "number"
              ? (item.cover_rate * 100).toFixed(0) + "%（命中 " +
                (item.hit || 0) + "/" + (item.total || 0) + " 题）"
              : "—";
          // 明确区分三种模式：自检（未写入）/ 已提交 / 仅保存
          var mode = dry
            ? "仅自检（未写入）"
            : item.submitted === true || item.py_flag === ""
              ? "已提交"
              : "仅保存";
          return (
            "<tr><td>" +
            escapeHtml(item.title || item.work_id) +
            "</td><td>" +
            escapeHtml(String(item.hit || 0)) +
            "/" +
            escapeHtml(String(item.total || 0)) +
            "</td><td>" +
            escapeHtml(rate) +
            "</td><td>" +
            escapeHtml(mode) +
            "</td><td>" +
            escapeHtml(ok) +
            "</td><td>" +
            escapeHtml(item.error || "") +
            "</td></tr>"
          );
        })
        .join("");
      if (!data.results.length) {
        resultBox.innerHTML =
          '<div class="empty">' +
          escapeHtml(failed ? "任务失败：" + (data.error || "未知原因") : "本次没有处理任何作业") +
          "</div>";
        return;
      }
      var summaryLine =
        '<p class="muted">共 ' + data.results.length + " 份 · 成功 " +
        (data.succeeded || 0) + " · 仅保存 " + (data.saved_only || 0) +
        " · 失败 " + (data.failed || 0) + "</p>";
      resultBox.innerHTML =
        summaryLine +
        '<div class="table-wrap"><table><thead><tr><th scope="col">作业</th><th scope="col">命中/题数</th>' +
        '<th scope="col">题库覆盖率</th><th scope="col">模式</th><th scope="col">结果</th><th scope="col">错误</th></tr></thead><tbody>' +
        rowsHtml +
        "</tbody></table></div>";
    } else if (data.error) {
      resultBox.innerHTML = '<div class="empty">' + escapeHtml(data.error) + "</div>";
    }
  }

  var STATUS_TEXT = {
    queued: "排队中",
    running: "运行中",
    stopping: "正在停止",
    success: "已完成",
    failed: "失败",
    stopped: "已停止",
  };

  function statusText(value) {
    return STATUS_TEXT[value] || value;
  }

  function setJobStatus(text, jobId, active) {
    jobStatus.textContent = text;
    var actions = document.getElementById("hw-job-actions");
    if (!actions) {
      return;
    }
    actions.innerHTML = active && jobId
      ? '<button class="text-button danger-text" type="button" data-hw-stop="' +
        jobId + '">停止</button>'
      : "";
  }

  function fetchLog(jobId) {
    fetch("/homework/jobs/" + jobId + "/log", { credentials: "same-origin" })
      .then(function (response) {
        return response.ok ? response.json() : { log: "" };
      })
      .then(function (payload) {
        if (payload && payload.log) {
          // 双保险：后端已剥 ANSI，这里再兜一次，避免历史日志里的转义串
          logBox.textContent = payload.log
            .replace(/\u001b\[[0-9;]*[A-Za-z]/g, "")
            .slice(-20000);
        }
      })
      .catch(function () {});
  }

  function poll(jobId) {
    currentJob = jobId;
    fetch("/homework/jobs/" + jobId, { credentials: "same-origin" })
      .then(function (response) {
        return response.json();
      })
      .then(function (payload) {
        var active = ["queued", "running", "stopping"].includes(payload.status);
        setJobStatus("任务 #" + jobId + " · " + statusText(payload.status), jobId, active);
        if (active) {
          fetchLog(jobId);
          var details = document.querySelector(".hw-log-wrap");
          if (details && !details.open) {
            details.open = true;
          }
          pollTimer = window.setTimeout(function () {
            poll(jobId);
          }, 1500);
          return;
        }
        window.clearTimeout(pollTimer);
        pollTimer = null;
        setJobStatus(
          "任务 #" + jobId + " · " + statusText(payload.status) +
            (payload.error ? " · " + payload.error : ""),
          jobId,
          false
        );
        renderSummary(payload);
        fetchLog(jobId);
        if (payload.action === "list") {
          listStatus.textContent =
            payload.status === "success"
              ? "列表已更新"
              : "列表拉取失败：" + (payload.error || "未知原因");
        }
      })
      .catch(function (error) {
        window.clearTimeout(pollTimer);
        setJobStatus("任务状态查询失败：" + error);
      });
  }

  function createJob(action, extra) {
    var form = new FormData();
    form.append("csrf_token", csrf);
    form.append("action", action);
    var profileSelect = document.querySelector('#hw-list-form select[name="profile_id"]');
    if (profileSelect) {
      form.append("profile_id", profileSelect.value);
    }
    if (extra) {
      Object.keys(extra).forEach(function (key) {
        var value = extra[key];
        if (Array.isArray(value)) {
          value.forEach(function (item) {
            form.append(key, item);
          });
        } else {
          form.append(key, value);
        }
      });
    }

    fetch(jobUrl, {
      method: "POST",
      body: form,
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrf },
    })
      .then(function (response) {
        return response.json().then(function (payload) {
          return { status: response.status, payload: payload };
        });
      })
      .then(function (result) {
        if (result.payload && result.payload.job_id) {
          poll(result.payload.job_id);
        }
        if (!result.payload || !result.payload.ok) {
          setJobStatus("启动失败：" + ((result.payload && result.payload.error) || "未知原因"));
        } else {
          setJobStatus("任务已提交，等待执行…");
        }
      })
      .catch(function (error) {
        setJobStatus("提交失败：" + error);
      });
  }

  document.getElementById("hw-list-form").addEventListener("submit", function (event) {
    event.preventDefault();
    listStatus.textContent = "拉取中…";
    renderEmpty("正在拉取作业列表…");
    createJob("list");
  });

  actionButtons.forEach(function (button) {
    var action = button.dataset.hwAction;
    if (action === "list") {
      return;
    }
    button.addEventListener("click", function () {
      if (answerBlocked) {
        setJobStatus("作业答题已暂停：请先在「任务配置 → 作业自动答题」启用");
        return;
      }
      var workIds = selectedWorkIds();
      if (!workIds.length) {
        setJobStatus("请先勾选要处理的作业");
        return;
      }
      if (action === "dry") {
        createJob("answer", { work_id: workIds, dry_run: "1" });
        setJobStatus("解析自检中…");
        return;
      }
      if (action === "submit") {
        var message = button.dataset.confirm || "确认提交所选作业？";
        if (!window.confirm(message)) {
          return;
        }
        createJob("answer", { work_id: workIds, mode: "submit" });
        setJobStatus("提交中…");
        return;
      }
      createJob("answer", { work_id: workIds, mode: "save" });
      setJobStatus("保存中…");
    });
  });

  if (checkAll) {
    checkAll.addEventListener("change", function () {
      Array.prototype.slice
        .call(rows.querySelectorAll('input[name="hw-work"]:not([disabled])'))
        .forEach(function (input) {
          input.checked = checkAll.checked;
        });
    });
  }

  if (app.dataset.activeJob) {
    poll(parseInt(app.dataset.activeJob, 10));
  }

  // 停止运行中的任务（事件委托：按钮由模板按状态渲染）
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-hw-stop]");
    if (!button) {
      return;
    }
    var jobId = button.dataset.hwStop;
    if (!jobId || !window.confirm("确认停止作业任务 #" + jobId + "？")) {
      return;
    }
    fetch("/homework/jobs/" + jobId + "/stop", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrf },
    })
      .then(function (response) {
        return response.json().then(function (payload) {
          return { status: response.status, payload: payload };
        });
      })
      .then(function (result) {
        if (result.payload && result.payload.ok) {
          window.clearTimeout(pollTimer);
          if (result.payload.status === "stopping") {
            setJobStatus("任务 #" + jobId + " 正在停止", jobId, true);
            poll(jobId);
          } else {
            setJobStatus("任务 #" + jobId + " 已停止");
            window.location.reload();
          }
        } else {
          setJobStatus(
            "停止失败：" + ((result.payload && result.payload.error) || "未知原因")
          );
        }
      })
      .catch(function (error) {
        setJobStatus("停止请求失败：" + error);
      });
  });
})();
