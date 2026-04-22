(function () {
  const statusText = document.getElementById("status-text");
  const refreshButton = document.getElementById("refresh-button");
  const projectMeta = document.getElementById("project-meta");
  const featureInspect = document.getElementById("feature-inspect");
  const businessPlanMeta = document.getElementById("business-plan-meta");
  const businessPlanStatus = document.getElementById("business-plan-status");
  const businessPlanContent = document.getElementById("business-plan-content");
  const mapElement = document.getElementById("map");

  const numberFormatter = new Intl.NumberFormat("uk-UA", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 1,
  });
  const dateTimeFormatter = new Intl.DateTimeFormat("uk-UA", {
    dateStyle: "medium",
    timeStyle: "short",
  });

  let map;
  let imageLayer;
  let vectorLayer;
  let bootstrapPayload;
  let projectionCode;
  let snapshotFeatureIndex = [];
  let activeCropName = null;
  let currentBusinessPlanPayload = null;

  function setStatus(text) {
    statusText.textContent = text;
  }

  function setBusinessPlanState(state, text) {
    businessPlanStatus.dataset.state = state;
    businessPlanStatus.textContent = text;
  }

  function formatTimestamp(value) {
    if (!value) {
      return null;
    }
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) {
      return String(value);
    }
    return dateTimeFormatter.format(parsed);
  }

  function formatPercent(value) {
    if (value === null || value === undefined || Number.isNaN(value)) {
      return "Немає даних";
    }
    return numberFormatter.format(value) + "%";
  }

  function formatDisplayValue(value) {
    if (value === null || value === undefined || value === "") {
      return "Немає даних";
    }
    return String(value);
  }

  function renderProjectMeta(bootstrap, snapshot) {
    projectMeta.innerHTML = "";
    const entries = [
      ["Проєкт", bootstrap?.project?.name || "(без назви)"],
      ["Шлях", bootstrap?.project?.path || "(не збережено)"],
      ["СК", snapshot?.view?.crs_authid || bootstrap?.view?.crs_authid || "невідомо"],
      [
        "Шари",
        String(
          (bootstrap?.layers || []).filter(function (layer) {
            return layer.visible;
          }).length || snapshot?.feature_layers?.length || 0
        ),
      ],
      ["Оновлено", formatTimestamp(snapshot?.snapshot_created_at || bootstrap?.snapshot_created_at) || "Немає даних"],
    ];

    for (const entry of entries) {
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = entry[0];
      dd.textContent = entry[1];
      projectMeta.appendChild(dt);
      projectMeta.appendChild(dd);
    }
  }

  function formatInspectLabel(key) {
    return (
      {
        layer_name: "Шар",
        feature_id: "ID об'єкта",
      }[key] || String(key).replace(/_/g, " ")
    );
  }

  function formatInspectValue(value) {
    if (value === null || value === undefined || value === "") {
      return "Немає даних";
    }
    if (typeof value === "object") {
      return JSON.stringify(value);
    }
    return String(value);
  }

  function renderFeatureInspectMessage(message) {
    featureInspect.innerHTML = "";
    const paragraph = document.createElement("p");
    paragraph.className = "feature-inspect-empty";
    paragraph.textContent = message;
    featureInspect.appendChild(paragraph);
  }

  function renderFeatureInspect(properties) {
    featureInspect.innerHTML = "";
    const list = document.createElement("dl");
    list.className = "feature-inspect-list";
    const orderedKeys = ["layer_name", "feature_id"];
    const seen = new Set();

    for (const key of orderedKeys) {
      if (!Object.prototype.hasOwnProperty.call(properties, key)) {
        continue;
      }
      seen.add(key);
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = formatInspectLabel(key);
      dd.textContent = formatInspectValue(properties[key]);
      list.appendChild(dt);
      list.appendChild(dd);
    }

    for (const [key, value] of Object.entries(properties)) {
      if (seen.has(key)) {
        continue;
      }
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = formatInspectLabel(key);
      dd.textContent = formatInspectValue(value);
      list.appendChild(dt);
      list.appendChild(dd);
    }

    featureInspect.appendChild(list);
  }

  function renderBusinessPlanMessage(message) {
    businessPlanContent.innerHTML = "";
    const paragraph = document.createElement("p");
    paragraph.className = "placeholder";
    paragraph.textContent = message;
    businessPlanContent.appendChild(paragraph);
  }

  function fetchPlanCell(payload, rowIndex, colIndex) {
    const row = (payload.rows || []).find(function (item) {
      return item.index === rowIndex;
    });
    if (!row) {
      return "";
    }
    const cell = (row.cells || []).find(function (item) {
      return item.col === colIndex;
    });
    return cell?.text || "";
  }

  function expandExtentToAspectRatio(extent, widthPx, heightPx) {
    if (!Array.isArray(extent) || extent.length !== 4) {
      return extent;
    }

    const minX = Number(extent[0]);
    const minY = Number(extent[1]);
    const maxX = Number(extent[2]);
    const maxY = Number(extent[3]);
    const width = maxX - minX;
    const height = maxY - minY;
    const targetAspect = widthPx / heightPx;

    if (
      !Number.isFinite(minX) ||
      !Number.isFinite(minY) ||
      !Number.isFinite(maxX) ||
      !Number.isFinite(maxY) ||
      !Number.isFinite(width) ||
      !Number.isFinite(height) ||
      !Number.isFinite(targetAspect) ||
      width <= 0 ||
      height <= 0 ||
      targetAspect <= 0
    ) {
      return extent;
    }

    const currentAspect = width / height;
    if (Math.abs(currentAspect - targetAspect) < 1e-6) {
      return [minX, minY, maxX, maxY];
    }

    const centerX = (minX + maxX) / 2;
    const centerY = (minY + maxY) / 2;
    let nextWidth = width;
    let nextHeight = height;

    // Expand the shorter axis so the requested PNG matches the browser viewport
    // without stretching the original QGIS map extent.
    if (currentAspect < targetAspect) {
      nextWidth = height * targetAspect;
    } else {
      nextHeight = width / targetAspect;
    }

    return [
      centerX - nextWidth / 2,
      centerY - nextHeight / 2,
      centerX + nextWidth / 2,
      centerY + nextHeight / 2,
    ];
  }

  function parsePlanNumber(text) {
    const raw = String(text || "").trim().replace(/\s+/g, "").replace(",", ".");
    const normalized = raw.toLowerCase();
    if (!normalized || normalized === "-" || normalized === "x" || normalized === "\\u0445") {
      return null;
    }
    const value = Number(normalized);
    return Number.isFinite(value) ? value : null;
  }

  function buildPlanModel(payload) {
    const crops = (payload.rows || [])
      .filter(function (row) {
        return row.index >= 6 && row.index < 20;
      })
      .map(function (row) {
        const incomeValue = parsePlanNumber(fetchPlanCell(payload, row.index, 9));
        const costValue = parsePlanNumber(fetchPlanCell(payload, row.index, 13));
        const profitValue = parsePlanNumber(fetchPlanCell(payload, row.index, 17));
        const afterVatValue = parsePlanNumber(fetchPlanCell(payload, row.index, 21));
        const areaValue = parsePlanNumber(fetchPlanCell(payload, row.index, 3));
        return {
          name: fetchPlanCell(payload, row.index, 2).trim(),
          area: fetchPlanCell(payload, row.index, 3),
          areaValue: areaValue,
          yield: fetchPlanCell(payload, row.index, 6),
          sales: fetchPlanCell(payload, row.index, 7),
          price: fetchPlanCell(payload, row.index, 8),
          income: fetchPlanCell(payload, row.index, 9),
          incomeValue: incomeValue,
          costs: fetchPlanCell(payload, row.index, 13),
          costValue: costValue,
          profit: fetchPlanCell(payload, row.index, 17),
          profitValue: profitValue,
          afterVat: fetchPlanCell(payload, row.index, 21),
          afterVatValue: afterVatValue,
          margin: incomeValue ? ((profitValue || 0) / incomeValue) * 100 : null,
          tone: profitValue !== null && profitValue >= 0 ? "positive" : "negative",
        };
      })
      .filter(function (crop) {
        return crop.name && (crop.areaValue || crop.incomeValue || crop.costValue);
      });

    const topProfitCrop = crops.reduce(function (best, crop) {
      return !best || (crop.profitValue || -Infinity) > (best.profitValue || -Infinity) ? crop : best;
    }, null);
    const largestCrop = crops.reduce(function (best, crop) {
      return !best || (crop.areaValue || -Infinity) > (best.areaValue || -Infinity) ? crop : best;
    }, null);
    const highestCostCrop = crops.reduce(function (best, crop) {
      return !best || (crop.costValue || -Infinity) > (best.costValue || -Infinity) ? crop : best;
    }, null);
    const maxIncome = Math.max.apply(
      null,
      [0].concat(
        crops.map(function (crop) {
          return crop.incomeValue || 0;
        })
      )
    );
    const maxCosts = Math.max.apply(
      null,
      [0].concat(
        crops.map(function (crop) {
          return crop.costValue || 0;
        })
      )
    );

    return {
      region: fetchPlanCell(payload, 2, 2),
      title: fetchPlanCell(payload, 2, 8) || "Бізнес-план",
      updatedAt: fetchPlanCell(payload, 2, 16),
      usdRate: fetchPlanCell(payload, 3, 5),
      eurRate: fetchPlanCell(payload, 3, 7),
      totalArea: fetchPlanCell(payload, 20, 3),
      cropCount: String(crops.length),
      topProfitCrop: topProfitCrop,
      largestCrop: largestCrop,
      highestCostCrop: highestCostCrop,
      maxBarValue: Math.max(maxIncome, maxCosts, 1),
      metrics: [
        {
          label: "Дохід",
          tone: "income",
          total: fetchPlanCell(payload, 20, 9),
          perHa: fetchPlanCell(payload, 20, 10),
          usd: fetchPlanCell(payload, 20, 11),
          usdPerHa: fetchPlanCell(payload, 20, 12),
        },
        {
          label: "Витрати",
          tone: "costs",
          total: fetchPlanCell(payload, 23, 9),
          perHa: fetchPlanCell(payload, 23, 10),
          usd: fetchPlanCell(payload, 23, 11),
          usdPerHa: fetchPlanCell(payload, 23, 12),
        },
        {
          label: "Прибуток",
          tone: "profit",
          total: fetchPlanCell(payload, 24, 9),
          perHa: fetchPlanCell(payload, 24, 10),
          usd: fetchPlanCell(payload, 24, 11),
          usdPerHa: fetchPlanCell(payload, 24, 12),
        },
        {
          label: "Після ПДВ",
          tone: "after-vat",
          total: fetchPlanCell(payload, 25, 9),
          perHa: fetchPlanCell(payload, 25, 10),
          usd: fetchPlanCell(payload, 25, 11),
          usdPerHa: fetchPlanCell(payload, 25, 12),
        },
        {
          label: "ПДВ",
          tone: "vat",
          total: fetchPlanCell(payload, 20, 24),
          perHa: fetchPlanCell(payload, 20, 25),
          usd: fetchPlanCell(payload, 20, 26),
          usdPerHa: fetchPlanCell(payload, 20, 27),
        },
      ],
      crops: crops,
    };
  }

  function createChip(label, value) {
    if (!value) {
      return null;
    }
    const chip = document.createElement("div");
    const labelNode = document.createElement("span");
    const valueNode = document.createElement("strong");
    chip.className = "business-plan-chip";
    labelNode.className = "business-plan-chip-label";
    valueNode.className = "business-plan-chip-value";
    labelNode.textContent = label;
    valueNode.textContent = value;
    chip.appendChild(labelNode);
    chip.appendChild(valueNode);
    return chip;
  }

  function createMetricCard(metric) {
    const card = document.createElement("article");
    const label = document.createElement("p");
    const value = document.createElement("strong");
    const perHa = document.createElement("p");
    const usd = document.createElement("p");

    card.className = "business-plan-kpi-card tone-" + metric.tone;
    label.className = "business-plan-kpi-label";
    value.className = "business-plan-kpi-value";
    perHa.className = "business-plan-kpi-meta";
    usd.className = "business-plan-kpi-meta";

    label.textContent = metric.label;
    value.textContent = formatDisplayValue(metric.total);
    perHa.textContent = "На 1 га: " + formatDisplayValue(metric.perHa);
    usd.textContent = "USD: " + formatDisplayValue(metric.usd) + " | USD/га: " + formatDisplayValue(metric.usdPerHa);

    card.appendChild(label);
    card.appendChild(value);
    card.appendChild(perHa);
    card.appendChild(usd);
    return card;
  }

  function createSparkRow(label, value, ratio, tone) {
    const spark = document.createElement("div");
    const sparkLabel = document.createElement("span");
    const valueLabel = document.createElement("span");
    const track = document.createElement("div");
    const fill = document.createElement("span");

    spark.className = "business-plan-spark";
    sparkLabel.className = "business-plan-spark-label";
    valueLabel.className = "business-plan-spark-caption";
    track.className = "business-plan-spark-track";
    fill.className = "business-plan-spark-fill tone-" + tone;

    sparkLabel.textContent = label;
    valueLabel.textContent = formatDisplayValue(value);
    fill.style.width = Math.max(4, Math.round(Math.max(0, Math.min(1, ratio)) * 100)) + "%";

    track.appendChild(fill);
    spark.appendChild(sparkLabel);
    spark.appendChild(track);
    spark.appendChild(valueLabel);
    return spark;
  }

  function createSparkCell(crop, maxValue) {
    const cell = document.createElement("td");
    cell.className = "business-plan-inline-chart-cell";

    const incomeRatio = crop.incomeValue ? crop.incomeValue / maxValue : 0;
    const costRatio = crop.costValue ? crop.costValue / maxValue : 0;

    cell.appendChild(createSparkRow("Дохід", crop.income, incomeRatio, "income"));
    cell.appendChild(createSparkRow("Витрати", crop.costs, costRatio, "costs"));
    return cell;
  }

  function createDetailMetric(label, value) {
    const item = document.createElement("div");
    const labelNode = document.createElement("span");
    const valueNode = document.createElement("strong");

    item.className = "business-plan-detail-metric";
    labelNode.className = "business-plan-detail-label";
    valueNode.className = "business-plan-detail-value";
    labelNode.textContent = label;
    valueNode.textContent = formatDisplayValue(value);

    item.appendChild(labelNode);
    item.appendChild(valueNode);
    return item;
  }

  function renderSelectedCrop(crop) {
    const card = document.createElement("article");
    card.className = "business-plan-detail-card";
    if (!crop) {
      const paragraph = document.createElement("p");
      paragraph.className = "placeholder";
      paragraph.textContent = "Оберіть культуру в таблиці, щоб побачити деталі.";
      card.appendChild(paragraph);
      return card;
    }

    const header = document.createElement("div");
    const headerText = document.createElement("div");
    const title = document.createElement("h4");
    const subtitle = document.createElement("p");
    const pill = document.createElement("span");
    const grid = document.createElement("div");

    header.className = "business-plan-detail-header";
    title.className = "business-plan-detail-title";
    subtitle.className = "business-plan-detail-subtitle";
    pill.className = "business-plan-detail-pill tone-" + crop.tone;
    grid.className = "business-plan-detail-grid";

    title.textContent = crop.name;
    subtitle.textContent = "Оперативний зріз по площі, реалізації, доходу, витратах та чистому результату.";
    pill.textContent = crop.tone === "positive" ? "Прибуткова" : "Зі збитком";

    headerText.appendChild(title);
    headerText.appendChild(subtitle);
    header.appendChild(headerText);
    header.appendChild(pill);

    grid.appendChild(createDetailMetric("Площа, га", crop.area));
    grid.appendChild(createDetailMetric("Урожайність", crop.yield));
    grid.appendChild(createDetailMetric("Реалізація, т", crop.sales));
    grid.appendChild(createDetailMetric("Ціна за 1 т", crop.price));
    grid.appendChild(createDetailMetric("Дохід, грн", crop.income));
    grid.appendChild(createDetailMetric("Витрати, грн", crop.costs));
    grid.appendChild(createDetailMetric("Прибуток, грн", crop.profit));
    grid.appendChild(createDetailMetric("Після ПДВ, грн/га", crop.afterVat));
    grid.appendChild(createDetailMetric("Маржа", formatPercent(crop.margin)));

    card.appendChild(header);
    card.appendChild(grid);
    return card;
  }

  function buildHeroPanel(model, payload) {
    const hero = document.createElement("section");
    const main = document.createElement("div");
    const overline = document.createElement("p");
    const title = document.createElement("h3");
    const subtitle = document.createElement("p");
    const chipRow = document.createElement("div");
    const highlights = document.createElement("div");

    hero.className = "business-plan-hero";
    overline.className = "business-plan-overline";
    title.className = "business-plan-hero-title";
    subtitle.className = "business-plan-hero-subtitle";
    chipRow.className = "business-plan-chip-row";
    highlights.className = "business-plan-highlights";

    overline.textContent = model.region || "Агрономічний блок";
    title.textContent = model.title || "Бізнес-план";
    subtitle.textContent =
      "Перший лист книги показано як веб-модуль: ключові підсумки зверху, структуру витрат видно в рядках культур, а деталі відкриваються по кліку.";

    [
      createChip("Файл", payload.file_name),
      createChip("Лист", payload.sheet_name),
      createChip("Оновлено", model.updatedAt || formatTimestamp(payload.generated_at)),
      createChip("Курс $", model.usdRate),
      createChip("Курс €", model.eurRate),
      createChip("Площа, га", model.totalArea),
    ]
      .filter(Boolean)
      .forEach(function (chip) {
        chipRow.appendChild(chip);
      });

    main.appendChild(overline);
    main.appendChild(title);
    main.appendChild(subtitle);
    main.appendChild(chipRow);

    [
      {
        label: "Культур у плані",
        title: "Активні позиції",
        value: model.cropCount,
      },
      {
        label: "Лідер за прибутком",
        title: model.topProfitCrop?.name || "Немає даних",
        value: model.topProfitCrop?.profit || "Немає даних",
      },
      {
        label: "Найбільша площа",
        title: model.largestCrop?.name || "Немає даних",
        value: model.largestCrop?.area || "Немає даних",
      },
      {
        label: "Найвищі витрати",
        title: model.highestCostCrop?.name || "Немає даних",
        value: model.highestCostCrop?.costs || "Немає даних",
      },
    ].forEach(function (item) {
      const card = document.createElement("article");
      const label = document.createElement("p");
      const titleNode = document.createElement("strong");
      const value = document.createElement("span");

      card.className = "business-plan-highlight-card";
      label.className = "business-plan-highlight-label";
      titleNode.className = "business-plan-highlight-title";
      value.className = "business-plan-highlight-value";

      label.textContent = item.label;
      titleNode.textContent = item.title;
      value.textContent = item.value;

      card.appendChild(label);
      card.appendChild(titleNode);
      card.appendChild(value);
      highlights.appendChild(card);
    });

    hero.appendChild(main);
    hero.appendChild(highlights);
    return hero;
  }

  function buildMetricGrid(model) {
    const grid = document.createElement("section");
    grid.className = "business-plan-kpi-grid";
    model.metrics.forEach(function (metric) {
      grid.appendChild(createMetricCard(metric));
    });
    return grid;
  }

  function selectCrop(cropName) {
    activeCropName = cropName;
    if (currentBusinessPlanPayload) {
      renderBusinessPlan(currentBusinessPlanPayload);
    }
  }

  function buildCropSection(model) {
    const section = document.createElement("section");
    const header = document.createElement("div");
    const headerText = document.createElement("div");
    const heading = document.createElement("h3");
    const description = document.createElement("p");
    const badge = document.createElement("span");
    const layout = document.createElement("div");
    const tableWrap = document.createElement("div");
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    const tbody = document.createElement("tbody");
    const headerRow = document.createElement("tr");
    const selectedCrop = model.crops.find(function (crop) {
      return crop.name === activeCropName;
    }) || model.topProfitCrop || model.crops[0] || null;

    section.className = "business-plan-section";
    header.className = "business-plan-section-header";
    badge.className = "business-plan-inline-badge";
    layout.className = "business-plan-crop-layout";
    tableWrap.className = "business-plan-crop-table-wrap";
    table.className = "business-plan-crop-table";

    heading.textContent = "Культури";
    description.textContent =
      "Назви культур клікабельні. У колонці доходу та витрат смуги показують відносну вагу рядка всередині всього плану.";
    badge.textContent = model.crops.length + " рядків";

    headerText.appendChild(heading);
    headerText.appendChild(description);
    header.appendChild(headerText);
    header.appendChild(badge);

    ["Культура", "Площа, га", "Урожайність", "Реалізація, т", "Ціна, грн/т", "Дохід / витрати", "Прибуток, грн", "Після ПДВ, грн/га"].forEach(
      function (label) {
        const th = document.createElement("th");
        th.textContent = label;
        headerRow.appendChild(th);
      }
    );

    thead.appendChild(headerRow);

    model.crops.forEach(function (crop) {
      const row = document.createElement("tr");
      const nameCell = document.createElement("td");
      const trigger = document.createElement("button");
      const meta = document.createElement("span");
      const areaCell = document.createElement("td");
      const yieldCell = document.createElement("td");
      const salesCell = document.createElement("td");
      const priceCell = document.createElement("td");
      const profitCell = document.createElement("td");
      const afterVatCell = document.createElement("td");

      row.className = "business-plan-row";
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      row.setAttribute("aria-label", "Показати деталі для культури " + crop.name);
      if (selectedCrop && selectedCrop.name === crop.name) {
        row.classList.add("is-active");
      }

      nameCell.className = "business-plan-crop-name";
      trigger.className = "business-plan-crop-trigger";
      trigger.type = "button";
      trigger.textContent = crop.name;
      meta.className = "business-plan-crop-meta";
      meta.textContent = "Маржа: " + formatPercent(crop.margin);

      areaCell.className = "business-plan-number";
      yieldCell.className = "business-plan-number";
      salesCell.className = "business-plan-number";
      priceCell.className = "business-plan-number";
      profitCell.className = "business-plan-number business-plan-profit-cell";
      afterVatCell.className = "business-plan-number";

      profitCell.dataset.tone = crop.tone;
      areaCell.textContent = formatDisplayValue(crop.area);
      yieldCell.textContent = formatDisplayValue(crop.yield);
      salesCell.textContent = formatDisplayValue(crop.sales);
      priceCell.textContent = formatDisplayValue(crop.price);
      profitCell.textContent = formatDisplayValue(crop.profit);
      afterVatCell.textContent = formatDisplayValue(crop.afterVat);

      nameCell.appendChild(trigger);
      nameCell.appendChild(meta);

      row.appendChild(nameCell);
      row.appendChild(areaCell);
      row.appendChild(yieldCell);
      row.appendChild(salesCell);
      row.appendChild(priceCell);
      row.appendChild(createSparkCell(crop, model.maxBarValue));
      row.appendChild(profitCell);
      row.appendChild(afterVatCell);

      row.addEventListener("click", function () {
        selectCrop(crop.name);
      });
      row.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectCrop(crop.name);
        }
      });
      trigger.addEventListener("click", function (event) {
        event.stopPropagation();
        selectCrop(crop.name);
      });

      tbody.appendChild(row);
    });

    table.appendChild(thead);
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    layout.appendChild(tableWrap);
    layout.appendChild(renderSelectedCrop(selectedCrop));
    section.appendChild(header);
    section.appendChild(layout);

    return section;
  }

  function renderBusinessPlan(payload) {
    currentBusinessPlanPayload = payload;
    businessPlanContent.innerHTML = "";

    if (!payload || !payload.available) {
      businessPlanMeta.textContent = payload?.error || "Файл бізнес-плану недоступний.";
      setBusinessPlanState(payload?.error ? "error" : "missing", payload?.error ? "Помилка" : "Немає");
      renderBusinessPlanMessage(payload?.error || "Немає доступного бізнес-плану.");
      return;
    }

    const model = buildPlanModel(payload);
    const sourceLabel = payload.source === "snapshot" ? "Кеш" : "Оновлено";
    const metaParts = [
      payload.file_name,
      "Лист: " + payload.sheet_name,
      "Діапазон: " + payload.range,
    ];
    if (payload.snapshot_created_at || payload.generated_at) {
      metaParts.push("Знімок: " + formatTimestamp(payload.snapshot_created_at || payload.generated_at));
    }
    if (payload.source === "snapshot") {
      metaParts.push("Показано кешовану версію");
    }
    businessPlanMeta.textContent = metaParts.join(" • ");
    setBusinessPlanState(payload.source === "snapshot" ? "cached" : "ready", sourceLabel);

    if (!model.crops.length) {
      renderBusinessPlanMessage("У видимому діапазоні не знайдено жодної культури з фінансовими даними.");
      return;
    }

    if (
      !activeCropName ||
      !model.crops.some(function (crop) {
        return crop.name === activeCropName;
      })
    ) {
      activeCropName = model.topProfitCrop?.name || model.crops[0].name;
    }

    if (payload.live_error) {
      const notice = document.createElement("div");
      notice.className = "business-plan-inline-badge";
      notice.textContent = "Live-файл зараз недоступний, тому показано останній збережений знімок.";
      businessPlanContent.appendChild(notice);
    }

    const dashboard = document.createElement("div");
    dashboard.className = "business-plan-dashboard";
    dashboard.appendChild(buildHeroPanel(model, payload));
    dashboard.appendChild(buildMetricGrid(model));
    dashboard.appendChild(buildCropSection(model));
    businessPlanContent.appendChild(dashboard);
  }

  function ensureProjection(view) {
    if (view.proj4 && window.proj4 && ol.proj && ol.proj.proj4) {
      proj4.defs(view.crs_authid, view.proj4);
      ol.proj.proj4.register(proj4);
    }
    let projection = ol.proj.get(view.crs_authid);
    if (!projection) {
      projection = new ol.proj.Projection({
        code: view.crs_authid,
        units: view.crs_authid === "EPSG:4326" ? "degrees" : "m",
        extent: view.extent,
      });
      ol.proj.addProjection(projection);
    }
    projection.setExtent(view.extent);
    return projection;
  }

  function createInspectStyle() {
    return new ol.style.Style({
      stroke: new ol.style.Stroke({ color: "rgba(255, 255, 255, 0.001)", width: 14 }),
      fill: new ol.style.Fill({ color: "rgba(255, 255, 255, 0.001)" }),
      image: new ol.style.Circle({
        radius: 10,
        fill: new ol.style.Fill({ color: "rgba(255, 255, 255, 0.001)" }),
        stroke: new ol.style.Stroke({ color: "rgba(255, 255, 255, 0.001)", width: 3 }),
      }),
    });
  }

  function pointInRing(point, ring) {
    let inside = false;
    for (let index = 0, previous = ring.length - 1; index < ring.length; previous = index++) {
      const xi = ring[index][0];
      const yi = ring[index][1];
      const xj = ring[previous][0];
      const yj = ring[previous][1];
      const intersects =
        yi > point[1] !== yj > point[1] &&
        point[0] < ((xj - xi) * (point[1] - yi)) / ((yj - yi) || 1e-12) + xi;
      if (intersects) {
        inside = !inside;
      }
    }
    return inside;
  }

  function pointInPolygon(point, polygon) {
    if (!polygon || !polygon.length) {
      return false;
    }
    if (!pointInRing(point, polygon[0])) {
      return false;
    }
    for (let index = 1; index < polygon.length; index += 1) {
      if (pointInRing(point, polygon[index])) {
        return false;
      }
    }
    return true;
  }

  function pointInGeometry(point, geometry) {
    if (!geometry || !geometry.type) {
      return false;
    }
    if (geometry.type === "Polygon") {
      return pointInPolygon(point, geometry.coordinates);
    }
    if (geometry.type === "MultiPolygon") {
      return geometry.coordinates.some(function (polygon) {
        return pointInPolygon(point, polygon);
      });
    }
    return false;
  }

  function buildSnapshotFeatureIndex(snapshot) {
    snapshotFeatureIndex = [];
    for (const layer of snapshot.feature_layers || []) {
      const dataProjection = layer.geojson_crs_authid || "EPSG:4326";
      for (const feature of layer.geojson?.features || []) {
        snapshotFeatureIndex.push({
          layerName: layer.layer_name,
          dataProjection: dataProjection,
          feature: feature,
        });
      }
    }
  }

  function findSnapshotFeatureAtCoordinate(coordinate, currentProjectionCode) {
    for (const item of snapshotFeatureIndex) {
      const point =
        item.dataProjection === currentProjectionCode
          ? coordinate
          : ol.proj.transform(coordinate, currentProjectionCode, item.dataProjection);
      if (pointInGeometry(point, item.feature.geometry)) {
        return item;
      }
    }
    return null;
  }

  function findFeatureAtCoordinate(mapInstance, vectorLayerInstance, coordinate) {
    const source = vectorLayerInstance?.getSource();
    if (!source) {
      return null;
    }

    const resolution = mapInstance?.getView()?.getResolution() || 1;
    const tolerance = resolution * 6;
    const hitExtent = [
      coordinate[0] - tolerance,
      coordinate[1] - tolerance,
      coordinate[0] + tolerance,
      coordinate[1] + tolerance,
    ];

    let exactMatch = null;
    let nearestMatch = null;
    let nearestDistance = Number.POSITIVE_INFINITY;

    source.forEachFeatureInExtent(hitExtent, function (feature) {
      const geometry = feature.getGeometry();
      if (!geometry) {
        return;
      }
      if (typeof geometry.intersectsCoordinate === "function" && geometry.intersectsCoordinate(coordinate)) {
        exactMatch = feature;
        return;
      }
      const closestPoint = geometry.getClosestPoint(coordinate);
      const dx = closestPoint[0] - coordinate[0];
      const dy = closestPoint[1] - coordinate[1];
      const distance = Math.sqrt(dx * dx + dy * dy);
      if (distance < nearestDistance) {
        nearestDistance = distance;
        nearestMatch = feature;
      }
    });

    return exactMatch || nearestMatch;
  }

  function createView(view, projection) {
    return new ol.View({
      projection: projection,
      center: view.center || ol.extent.getCenter(view.extent),
      rotation: view.rotation || 0,
      zoom: 2,
    });
  }

  function createMap(view, projection) {
    if (map) {
      map.setTarget(null);
    }

    imageLayer = new ol.layer.Image();
    vectorLayer = new ol.layer.Vector({
      source: new ol.source.Vector({ features: [] }),
      style: createInspectStyle(),
    });

    map = new ol.Map({
      target: "map",
      layers: [imageLayer, vectorLayer],
      view: createView(view, projection),
    });

    map.on("singleclick", function (event) {
      const snapshotHit = projectionCode ? findSnapshotFeatureAtCoordinate(event.coordinate, projectionCode) : null;
      if (snapshotHit) {
        renderFeatureInspect(serializeSnapshotFeature(snapshotHit));
        return;
      }

      const hitFeature = findFeatureAtCoordinate(map, vectorLayer, event.coordinate);
      if (!hitFeature) {
        renderFeatureInspectMessage("На цій точці не знайдено об'єктів.");
        return;
      }
      renderFeatureInspect(serializeFeatureProperties(hitFeature));
    });

    window.setTimeout(function () {
      map.updateSize();
    }, 0);
  }

  function serializeFeatureProperties(feature) {
    const properties = { ...feature.getProperties() };
    delete properties.geometry;
    properties.feature_id = feature.getId() || properties.feature_id || null;
    return properties;
  }

  function serializeSnapshotFeature(item) {
    const properties = { ...(item.feature.properties || {}) };
    properties.layer_name = item.layerName;
    properties.feature_id = item.feature.id || null;
    return properties;
  }

  function updateSnapshot(snapshot) {
    const projection = ensureProjection(snapshot.view);
    const previousCode = projectionCode;
    projectionCode = snapshot.view.crs_authid;

    if (!map || previousCode !== projectionCode) {
      createMap(snapshot.view, projection);
    }

    const imageUrl = snapshot.map_image_url + (snapshot.map_image_url.indexOf("?") === -1 ? "?v=" : "&v=") + Date.now();
    imageLayer.setSource(
      new ol.source.ImageStatic({
        url: imageUrl,
        projection: projection,
        imageExtent: snapshot.view.extent,
      })
    );

    const format = new ol.format.GeoJSON();
    const features = [];
    for (const layer of snapshot.feature_layers || []) {
      const layerFeatures = format.readFeatures(layer.geojson, {
        dataProjection: layer.geojson_crs_authid || "EPSG:4326",
        featureProjection: snapshot.view.crs_authid,
      });
      for (const feature of layerFeatures) {
        feature.set("layer_name", layer.layer_name);
      }
      features.push.apply(features, layerFeatures);
    }

    vectorLayer.setSource(new ol.source.Vector({ features: features }));
    buildSnapshotFeatureIndex(snapshot);
    renderProjectMeta(bootstrapPayload, snapshot);
    map.getView().fit(snapshot.view.extent, {
      size: map.getSize(),
      padding: [24, 24, 24, 24],
      duration: 150,
      maxZoom: 19,
    });

    if (snapshot.source === "snapshot") {
      setStatus("Завантажено кешований знімок QGIS.");
    } else if ((snapshot.warnings || []).length) {
      setStatus("Знімок QGIS оновлено з попередженням.");
    } else {
      setStatus("Завантажено знімок із live QGIS.");
    }

    renderFeatureInspectMessage("Клацніть по об'єкту на карті, щоб переглянути атрибути.");
  }

  async function fetchJson(url, options) {
    const response = await fetch(url, options);
    const text = await response.text();
    let payload = null;

    if (text) {
      try {
        payload = JSON.parse(text);
      } catch (error) {
        payload = text;
      }
    }

    if (!response.ok) {
      throw new Error(payload?.detail || payload?.error || text || response.statusText);
    }

    return payload;
  }

  function buildSnapshotRequest() {
    if (!bootstrapPayload?.view) {
      throw new Error("Bootstrap з QGIS ще не завантажений.");
    }

    const defaultSize = bootstrapPayload.view.canvas_size || [1280, 720];
    const size = [
      Math.max(320, Math.round(mapElement.clientWidth || defaultSize[0] || 1280)),
      Math.max(240, Math.round(mapElement.clientHeight || defaultSize[1] || 720)),
    ];
    const extent = expandExtentToAspectRatio(bootstrapPayload.view.extent, size[0], size[1]);

    const visibleLayerIds = (bootstrapPayload.layers || [])
      .filter(function (layer) {
        return layer.visible;
      })
      .map(function (layer) {
        return layer.id;
      });
    const inspectableLayerIds = (bootstrapPayload.layers || [])
      .filter(function (layer) {
        return layer.visible && layer.inspectable;
      })
      .map(function (layer) {
        return layer.id;
      });

    return {
      view: {
        crs_authid: bootstrapPayload.view.crs_authid,
        extent: extent,
        size: size,
        dpi: bootstrapPayload.refresh_defaults?.dpi || 96,
      },
      visible_layer_ids: visibleLayerIds,
      inspectable_layer_ids: inspectableLayerIds,
    };
  }

  async function loadBootstrap() {
    bootstrapPayload = await fetchJson("/api/bootstrap");
    renderProjectMeta(bootstrapPayload, null);
    return bootstrapPayload;
  }

  async function refreshBusinessPlan() {
    setBusinessPlanState("loading", "Завантаження");
    const payload = await fetchJson("/api/business-plan");
    renderBusinessPlan(payload);
    return payload;
  }

  async function refreshFromQgis() {
    refreshButton.disabled = true;
    try {
      setStatus("Оновлення з QGIS...");
      await loadBootstrap();
      const snapshot = await fetchJson("/api/snapshot", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildSnapshotRequest()),
      });
      updateSnapshot(snapshot);
      await refreshBusinessPlan();
    } finally {
      refreshButton.disabled = false;
    }
  }

  async function bootstrap() {
    renderFeatureInspectMessage("Клацніть по об'єкту на карті після завантаження знімка.");
    renderBusinessPlanMessage("Завантаження бізнес-плану...");

    const planPromise = refreshBusinessPlan().catch(function (error) {
      console.error(error);
      setBusinessPlanState("error", "Помилка");
      renderBusinessPlanMessage(error.message || String(error));
    });

    try {
      refreshButton.disabled = true;
      setStatus("Завантаження знімка з QGIS...");
      await loadBootstrap();
      const snapshot = await fetchJson("/api/snapshot", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildSnapshotRequest()),
      });
      updateSnapshot(snapshot);
    } catch (error) {
      console.error(error);
      setStatus("Не вдалося отримати дані з QGIS.");
      renderFeatureInspectMessage(error.message || String(error));
    } finally {
      refreshButton.disabled = false;
    }

    await planPromise;
  }

  refreshButton.addEventListener("click", function () {
    refreshFromQgis().catch(function (error) {
      console.error(error);
      setStatus("Оновлення з QGIS завершилося помилкою.");
      renderFeatureInspectMessage(error.message || String(error));
    });
  });

  bootstrap();
})();

