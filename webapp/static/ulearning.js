/* 优学院页面交互（CSP 禁止内联脚本，逻辑全部在此文件）。 */
(function () {
  "use strict";

  var app = document.getElementById("ul-app");
  if (!app) {
    return;
  }

  var csrf = app.dataset.csrf || "";
  var jobUrl = app.dataset.jobUrl || "/ulearning/jobs";
  var treeBox = document.getElementById("ul-tree");
  var treeStatus = document.getElementById("ul-tree-status");
  var selectionText = document.getElementById("ul-selection");
  var jobStatus = document.getElementById("ul-job-status");
  var logBox = document.getElementById("ul-log");
  var pollTimer = null;
  var courses = null;
  /* 选中的节点：{courses:Set, textbooks:Set, sections:Set, pages:Set} */
  var picked = {course: new Set(), textbook: new Set(), section: new Set(), page: new Set()};

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setStatus(text) {
    jobStatus.textContent = text;
  }

  function stopButton(jobId, active) {
    var button = document.querySelector("[data-ul-stop]");
    if (!button) {
      return;
    }
    if (active && jobId) {
      button.dataset.ulStop = jobId;
      button.hidden = false;
    } else {
      button.dataset.ulStop = "";
      button.hidden = true;
    }
  }

  /* ---------- 课件树渲染 ---------- */

  var KIND_LABEL = {course: "课程", textbook: "教材", chapter: "章", section: "节", page: "页面"};
  var TYPE_LABEL = {5: "文档/文本", 6: "视频", 7: "题目"};

  function nodeHtml(kind, id, name, extra) {
    var checked = picked[kind] && picked[kind].has(String(id)) ? " checked" : "";
    return (
      '<li role="treeitem"><label class="ul-node">' +
      '<input type="checkbox" data-kind="' + kind + '" data-id="' + escapeHtml(id) + '"' + checked + ">" +
      '<span class="ul-node-kind">' + (KIND_LABEL[kind] || kind) + "</span>" +
      "<span class=\"ul-node-name\">" + escapeHtml(name) + "</span>" +
      (extra ? '<span class="ul-node-extra">' + escapeHtml(extra) + "</span>" : "") +
      "</label>"
    );
  }

  function renderTree(payload) {
    courses = (payload && payload.courses) || [];
    if (!courses.length) {
      treeBox.innerHTML = '<li class="muted">这个账号下没有可运行的课程。</li>';
      return;
    }
    var html = courses
      .map(function (course) {
        var inner = (course.textbooks || [])
          .map(function (textbook) {
            var chapters = (textbook.chapters || [])
              .map(function (chapter) {
                var sections = (chapter.sections || [])
                  .map(function (section) {
                    var pages = (section.pages || [])
                      .map(function (page) {
                        return (
                          '<li role="treeitem">' +
                          nodeHtml("page", page.id, page.name,
                            (TYPE_LABEL[page.type] || "其他") + (page.complete ? " · 已完成" : "")) +
                          "</li>"
                        );
                      })
                      .join("");
                    return (
                      '<li role="treeitem">' +
                      nodeHtml("section", section.id, section.name, "待完成 " + (section.pending || 0)) +
                      (pages ? '<ul role="group">' + pages + "</ul>" : "") +
                      "</li>"
                    );
                  })
                  .join("");
                return (
                  '<li role="treeitem">' +
                  nodeHtml("chapter", chapter.id, chapter.name, "待完成 " + (chapter.pending || 0)) +
                  (sections ? '<ul role="group">' + sections + "</ul>" : "") +
                  "</li>"
                );
              })
              .join("");
            return (
              '<li role="treeitem">' +
              nodeHtml("textbook", textbook.id, textbook.name, "待完成 " + (textbook.pending || 0)) +
              (chapters ? '<ul role="group">' + chapters + "</ul>" : "") +
              "</li>"
            );
          })
          .join("");
        return (
          '<li role="treeitem">' +
          nodeHtml("course", course.id, course.name, "待完成 " + (course.pending || 0)) +
          (inner ? '<ul role="group">' + inner + "</ul>" : "") +
          "</li>"
        );
      })
      .join("");
    treeBox.innerHTML = html;
    updateSelection();
  }

  function updateSelection() {
    var parts = [];
    ["course", "textbook", "section", "page"].forEach(function (kind) {
      var count = picked[kind].size;
      if (count) {
        parts.push(KIND_LABEL[kind] + " " + count);
      }
    });
    selectionText.textContent = parts.length
      ? "已选择：" + parts.join("、") + "（只处理选中范围内的未完成页面）"
      : "未选择任何节点：将处理账号下全部未完成课件。";
  }

  /* 「读取课程」返回的是课程+教材两层，字段名与课件树不同，单独渲染 */
  function renderCourses(list) {
    courses = list || [];
    if (!courses.length) {
      treeBox.innerHTML = '<li class="muted">这个账号下没有可运行的课程。</li>';
      return;
    }
    treeBox.innerHTML = courses
      .map(function (course) {
        var textbooks = (course.textbooks || [])
          .map(function (textbook) {
            return (
              '<li role="treeitem">' +
              nodeHtml("textbook", textbook.textbookId, textbook.name, "状态 " + (textbook.status || "-")) +
              "</li>"
            );
          })
          .join("");
        return (
          '<li role="treeitem">' +
          nodeHtml("course", course.courseId,
            (course.name || "未命名") + " · " + (course.teacherName || ""),
            "进度 " + (course.learnProgress || 0) + "%") +
          (textbooks ? '<ul role="group">' + textbooks + "</ul>" : "") +
          "</li>"
        );
      })
      .join("");
    updateSelection();
  }

  /* 勾选父节点时把后代一起选上，取消同理，避免只选课程却漏掉下面的节 */
  function subtreeIds(input) {
    var ids = [];
    var item = input.closest("li");
    if (!item) {
      return ids;
    }
    item.querySelectorAll("input[data-kind]").forEach(function (child) {
      ids.push(child);
    });
    return ids;
  }

  treeBox.addEventListener("change", function (event) {
    var input = event.target;
    if (!input || input.tagName !== "INPUT") {
      return;
    }
    var kind = input.dataset.kind;
    var id = input.dataset.id;
    if (!kind || !id) {
      return;
    }
    var group = subtreeIds(input);
    group.forEach(function (child) {
      child.checked = input.checked;
      var childKind = child.dataset.kind;
      if (!picked[childKind]) {
        return;
      }
      if (input.checked) {
        picked[childKind].add(child.dataset.id);
      } else {
        picked[childKind].delete(child.dataset.id);
      }
    });
    updateSelection();
  });

  /* ---------- 任务 ---------- */

  function fetchLog(jobId) {
    fetch("/ulearning/jobs/" + jobId + "/log", { credentials: "same-origin" })
      .then(function (response) {
        return response.ok ? response.json() : { log: "" };
      })
      .then(function (payload) {
        if (payload && typeof payload.log === "string") {
          logBox.textContent = payload.log
            .replace(/\u001b\[[0-9;]*[A-Za-z]/g, "")
            .slice(-20000) || "（暂无日志）";
        }
      })
      .catch(function () {});
  }

  var STATUS_TEXT = {
    queued: "排队中",
    running: "运行中",
    stopping: "正在停止",
    success: "已完成",
    failed: "失败",
    stopped: "已停止",
  };

  function applyResult(jobId, action) {
    if (action !== "tree" && action !== "courses") {
      return;
    }
    fetch("/ulearning/jobs/" + jobId + "/result", { credentials: "same-origin" })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (payload) {
        if (!payload) {
          treeStatus.textContent = "结果读取失败，请重试";
          return;
        }
        if (payload.truncated) {
          treeStatus.textContent = payload.error || "结果过大，请缩小范围";
          return;
        }
        if (action === "tree" && Array.isArray(payload.courses)) {
          renderTree(payload);
          treeStatus.textContent = "课件树已更新（" + payload.courses.length + " 门课程）";
        } else if (action === "courses" && Array.isArray(payload.courses)) {
          renderCourses(payload.courses);
          treeStatus.textContent = "课程列表已更新（" + payload.courses.length + " 门），可继续读取课件树";
        } else {
          treeStatus.textContent = "结果为空，请重试";
        }
      })
      .catch(function () {
        treeStatus.textContent = "结果读取失败，请重试";
      });
  }

  function poll(jobId) {
    fetch("/ulearning/jobs/" + jobId, { credentials: "same-origin" })
      .then(function (response) {
        return response.json();
      })
      .then(function (payload) {
        var active = ["queued", "running", "stopping"].indexOf(payload.status) >= 0;
        setStatus("任务 #" + jobId + " · " + (STATUS_TEXT[payload.status] || payload.status));
        stopButton(jobId, active);
        fetchLog(jobId);
        if (active) {
          pollTimer = window.setTimeout(function () {
            poll(jobId);
          }, 1500);
          return;
        }
        window.clearTimeout(pollTimer);
        pollTimer = null;
        if (payload.error) {
          setStatus("任务 #" + jobId + " · " + (STATUS_TEXT[payload.status] || payload.status) + " · " + payload.error);
        }
        if (payload.status === "success") {
          applyResult(jobId, payload.action);
        }
      })
      .catch(function (error) {
        window.clearTimeout(pollTimer);
        setStatus("状态查询失败：" + error);
      });
  }

  function startJob(action) {
    var form = new FormData();
    form.append("csrf_token", csrf);
    form.append("action", action);
    var profileSelect = document.querySelector('select[name="profile_id"]');
    if (profileSelect) {
      form.append("profile_id", profileSelect.value);
    }
    if (action === "run") {
      ["course", "textbook", "section", "page"].forEach(function (kind) {
        picked[kind].forEach(function (id) {
          form.append(kind + "_id", id);
        });
      });
      ["document_min", "document_max", "question_min", "question_max",
       "content_min", "content_max", "sleep"].forEach(function (name) {
        var input = document.querySelector('#ul-app [name="' + name + '"]');
        if (input) {
          form.append(name, input.value);
        }
      });
      ["anti_detection", "full_run"].forEach(function (name) {
        var input = document.querySelector('#ul-app [name="' + name + '"]');
        form.append(name, input && input.checked ? "1" : "0");
      });
    }
    setStatus("提交中…");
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
          setStatus("启动失败：" + ((result.payload && result.payload.error) || "未知原因"));
        }
      })
      .catch(function (error) {
        setStatus("提交失败：" + error);
      });
  }

  document.addEventListener("click", function (event) {
    var actionButton = event.target.closest("[data-ul-action]");
    if (actionButton) {
      var action = actionButton.dataset.ulAction;
      if (action === "courses" || action === "tree") {
        treeStatus.textContent = action === "tree" ? "正在解析课件树…" : "正在读取课程…";
      }
      startJob(action);
      return;
    }
    var stopButtonEl = event.target.closest("[data-ul-stop]");
    if (!stopButtonEl) {
      return;
    }
    var jobId = stopButtonEl.dataset.ulStop;
    if (!jobId || !window.confirm("确认停止优学院任务 #" + jobId + "？")) {
      return;
    }
    fetch("/ulearning/jobs/" + jobId + "/stop", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrf },
    })
      .then(function (response) {
        return response.json();
      })
      .then(function (payload) {
        if (payload && payload.ok) {
          setStatus("任务 #" + jobId + " " + (payload.status === "stopping" ? "正在停止" : "已停止"));
          if (payload.status === "stopping") {
            poll(jobId);
          }
        } else {
          setStatus("停止失败：" + ((payload && payload.error) || "未知原因"));
        }
      })
      .catch(function (error) {
        setStatus("停止请求失败：" + error);
      });
  });

  if (app.dataset.activeJob) {
    poll(parseInt(app.dataset.activeJob, 10));
  }
  if (app.dataset.treeJob) {
    applyResult(parseInt(app.dataset.treeJob, 10), "tree");
  }
})();
