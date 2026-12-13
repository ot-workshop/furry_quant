import {
  Button,
  Col,
  Form,
  Input,
  InputNumber,
  Row,
  Select,
  Space,
} from "antd";
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import type { LabGoal, LabOptions } from "../api/alphaLab";
import { Disclosure } from "../components/Disclosure";
import { Section } from "../components/ui";
import AlphaSeedSources, { seedsFromText, seedLine } from "./AlphaSeedSources";

type NumberSpec = [key: string, label: string, step?: number, tooltip?: string];
export const goals: Record<LabGoal, string> = {
  sharpe: "最大夏普",
  volatility: "最低波动",
  drawdown: "最小回撤",
};
const rewardFields: NumberSpec[] = [
  [
    "sharpe",
    "夏普",
    0.1,
    "将扣费日均收益年化，减去年化无风险利率，再除以年化波动率。权重越大，越偏向单位波动下收益更高的公式。",
  ],
  [
    "volatility",
    "负年化波动",
    0.1,
    "将扣费日收益的标准差年化后取负。权重越大，越偏向日收益波动较小的公式。",
  ],
  [
    "drawdown",
    "低回撤",
    0.1,
    "衡量扣费净值从此前最高点下跌的最大幅度。权重越大，越偏向最大回撤较小的公式。",
  ],
  [
    "net",
    "扣费净收益",
    0.1,
    "按评分区间内扣费后的期末净值相对期初净值计算累计收益。权重越大，越偏向区间净收益较高的公式。",
  ],
  [
    "annual",
    "扣费年化",
    0.1,
    "按评分区间的交易日数和每年 252 个交易日，将扣费累计收益复利年化。权重越大，越偏向扣费年化收益较高的公式。",
  ],
  [
    "rank_ic",
    "Rank IC",
    0.1,
    "每日比较同一股票池内的因子排名与未来收益排名，再对有效日期的秩相关取平均。未来收益按下一交易日开盘到再下一交易日开盘计算。权重越大，越重视排序能力。",
  ],
  [
    "log_payoff",
    "对数盈亏比",
    0.1,
    "对「平均盈利日收益 ÷ 平均亏损日的亏损幅度」取对数，均使用扣费日收益。盈利日和亏损日各需至少 5 天。权重越大，越偏向盈亏比较高的公式。",
  ],
  [
    "turnover",
    "换手率惩罚",
    0.1,
    "按同批候选的日均换手率标准化计分。系数越大，联合奖励越偏向低换手公式。填 0 关闭这一项。",
  ],
];
const trainingFields: NumberSpec[] = [
  ["batch_size", "每批公式"],
  ["updates", "新增更新次数"],
  ["microbatch", "设备微批量"],
  ["seed", "随机种子"],
  ["learning_rate", "学习率", 0.0001],
  ["weight_decay", "AdamW 权重衰减", 0.001],
  ["lord_rate", "LoRD 衰减率", 0.0001],
  ["lord_iterations", "LoRD 迭代"],
  ["temperature", "采样温度", 0.1],
  ["max_tokens", "公式最大 token"],
  ["lookback", "上下文交易日"],
  ["context_tokens", "上下文 token 数"],
  ["anchors", "训练起点数"],
  ["episode_sessions", "每起点评分交易日"],
];
const portfolioFields: NumberSpec[] = [
  ["initial_cash", "初始资金（元）", 1000],
  ["topk", "持股数 Top K"],
  ["n_drop", "单日替换数"],
  ["risk_degree", "风险预算", 0.05],
  ["open_cost", "买入费率", 0.0001],
  ["close_cost", "卖出费率", 0.0001],
  ["min_cost", "最低费用（元）", 0.1],
  ["commission_rate", "佣金率", 0.0001],
  ["stamp_tax_rate", "印花税率", 0.0001],
  ["transfer_fee_rate", "过户费率", 0.00001],
  ["impact_cost", "冲击成本率", 0.0001],
];

export function NumericFields({
  path,
  fields,
  disabled = false,
}: {
  path: (string | number)[];
  fields: NumberSpec[];
  disabled?: boolean;
}) {
  return (
    <Row gutter={[16, 0]}>
      {fields.map(([key, label, step, tooltip]) => (
        <Col xs={24} sm={12} xl={8} key={key}>
          <Form.Item name={[...path, key]} label={label} tooltip={tooltip}>
            <InputNumber
              autoComplete="off"
              disabled={disabled}
              step={step ?? 1}
              style={{ width: "100%" }}
            />
          </Form.Item>
        </Col>
      ))}
    </Row>
  );
}

export function DatePair({
  path,
  name,
  disabled = false,
}: {
  path: (string | number)[];
  name: string;
  disabled?: boolean;
}) {
  return (
    <Row gutter={16}>
      <Col xs={24} sm={12}>
        <Form.Item
          name={[...path, 0]}
          label={`${name}开始`}
          rules={[{ required: true }]}
        >
          <Input disabled={disabled} type="date" autoComplete="off" />
        </Form.Item>
      </Col>
      <Col xs={24} sm={12}>
        <Form.Item
          name={[...path, 1]}
          label={`${name}结束`}
          rules={[{ required: true }]}
        >
          <Input disabled={disabled} type="date" autoComplete="off" />
        </Form.Item>
      </Col>
    </Row>
  );
}

export function BacktestFields({
  path = ["backtest"],
  disabled = false,
}: {
  path?: string[];
  disabled?: boolean;
}) {
  return (
    <>
      <NumericFields path={path} fields={portfolioFields} disabled={disabled} />
      <Form.Item
        name={[...path, "benchmark"]}
        label="评价基准"
        extra="留空沿用冻结快照的基准"
      >
        <Select
          allowClear
          disabled={disabled}
          options={[
            { value: "000001.SH", label: "上证指数" },
            { value: "000300.SH", label: "沪深300价格指数" },
            { value: "H00300.CSI", label: "沪深300全收益指数" },
            { value: "000905.SH", label: "中证500价格指数" },
            { value: "000852.SH", label: "中证1000价格指数" },
            { value: "399001.SZ", label: "深证成指" },
            { value: "399006.SZ", label: "创业板指数" },
          ]}
        />
      </Form.Item>
      <Row gutter={16}>
        <Col xs={24} sm={12} xl={8}>
          <Form.Item name={[...path, "cost_mode"]} label="交易费用模式">
            <Select
              disabled={disabled}
              options={[
                { value: "legacy", label: "固定买卖费率" },
                { value: "itemized", label: "A 股分项费用" },
              ]}
            />
          </Form.Item>
        </Col>
        <Col xs={24} sm={12} xl={8}>
          <Form.Item name={[...path, "tax_mode"]} label="印花税规则">
            <Select
              disabled={disabled}
              options={[
                { value: "historical", label: "按历史日期" },
                { value: "fixed", label: "固定费率" },
              ]}
            />
          </Form.Item>
        </Col>
        <Col xs={24} sm={12} xl={8}>
          <Form.Item name={[...path, "rebalance_frequency"]} label="交易频率">
            <Select
              disabled={disabled}
              options={[
                { value: "daily", label: "每日" },
                { value: "weekly", label: "每周" },
                { value: "monthly", label: "每月" },
              ]}
            />
          </Form.Item>
        </Col>
      </Row>
    </>
  );
}

export function SelectionFields() {
  return (
    <>
      {" "}
      <NumericFields
        path={["selection", "picks"]}
        fields={Object.entries(goals).map(([id, label]) => [
          id,
          label + "入池数",
          1,
          `按训练段的「${label}」目标排序，最多冻结这么多条通过筛选的公式。填 0 跳过该组，三个目标合计至少填 2。`,
        ])}
      />
      <NumericFields
        path={["selection"]}
        fields={[
          [
            "coverage",
            "最低股票覆盖",
            0.05,
            "每个训练交易日，至少有这个比例的股票能算出有限的因子值。例如 0.80 代表覆盖至少 80% 的股票。",
          ],
          [
            "valid_days",
            "最低有效日期比例",
            0.05,
            "训练段内至少有这个比例的日期同时达到股票覆盖门槛，并且当日因子值能区分股票。例如 0.95 代表至少 95% 的日期。",
          ],
          [
            "max_correlation",
            "最高绝对 Rank 相关性",
            0.01,
            "在训练段逐日计算候选和已入池公式的股票排名相关性，再对绝对值取平均。与任一已入池公式达到此上限就跳过。",
          ],
          [
            "minimum_invested",
            "最低持仓比例",
            0.05,
            "训练段日均股票仓位的下限。例如 0.80 要求平均至少 80% 的净值持有股票。填 0 取消这项门槛。",
          ],
          [
            "minimum_net",
            "最低扣费净收益",
            0.05,
            "训练段扣费累计收益的下限。例如填 0 要求净收益非负，填 0.05 要求至少 5%。留空取消这项门槛。",
          ],
        ]}
      />
    </>
  );
}

export function TrainingFields({
  options,
  locked,
  snapshotId,
}: {
  options: LabOptions;
  locked: boolean;
  snapshotId: string | undefined;
}) {
  const form = Form.useFormInstance();
  const snap = options.snapshots.find((item) => item.id === snapshotId);
  return (
    <>
      <Section
        title="数据与研究区间"
        description="更换快照后按可用交易日预填约 8∶2 的训练与验证区间，可手动调整。只验证冻结名单，失败不补位。"
      >
        <Form.Item name="name" label="模型名称" rules={[{ required: true }]}>
          <Input autoComplete="off" />
        </Form.Item>
        <Form.Item
          name={["data", "snapshot_id"]}
          label="行情快照"
          rules={[{ required: true }]}
        >
          <Select
            disabled={locked}
            showSearch
            optionFilterProp="label"
            onChange={(value) => {
              const snapshot = options.snapshots.find(
                (item) => item.id === value,
              );
              form.setFieldValue(["data", "codes"], []);
              form.setFieldValue(["data", "financial_version"], null);
              form.setFieldValue(
                "periods",
                snapshot?.periods ?? { train: ["", ""], validation: ["", ""] },
              );
              if (snapshot?.fields) {
                const current: string[] =
                  form.getFieldValue(["data", "fields"]) ?? [];
                form.setFieldValue(
                  ["data", "fields"],
                  current.filter((field) => snapshot.fields?.includes(field)),
                );
              }
              form.setFieldValue(
                ["backtest", "benchmark"],
                snapshot?.benchmark ?? null,
              );
            }}
            options={options.snapshots.map((item) => ({
              value: item.id,
              label: `${item.is_synthetic ? "合成行情" : "真实 A 股"} · ${item.codes.length} 只 · ${item.id}`,
            }))}
          />
        </Form.Item>
        <Row gutter={16}>
          <Col xs={24} lg={12}>
            <Form.Item
              name={["data", "codes"]}
              label="股票"
              extra="留空使用快照内全部股票"
            >
              <Select
                mode="multiple"
                disabled={locked || !snap}
                maxTagCount="responsive"
                placeholder="快照全部股票"
                options={snap?.codes.map((code) => ({
                  value: code,
                  label: code,
                }))}
              />
            </Form.Item>
          </Col>
          <Col xs={24} lg={12}>
            <Form.Item name={["data", "financial_version"]} label="基本面版本">
              <Input
                autoComplete="off"
                disabled={locked}
                placeholder="留空使用已发布的最新版本"
              />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item
          name={["data", "fields"]}
          label="模型词表及上下文字段"
          rules={[
            {
              type: "array",
              min: 2,
              required: true,
              message: "至少选择两个可用字段",
            },
          ]}
        >
          <Select
            mode="multiple"
            disabled={locked}
            maxTagCount="responsive"
            options={(snap?.fields ?? options.fields).map((field) => ({
              value: field,
              label: field,
            }))}
          />
        </Form.Item>
        {(["train", "validation"] as const).map((key, index) => (
          <DatePair
            key={key}
            path={["periods", key]}
            name={["训练期", "验证期"][index]}
            disabled={locked}
          />
        ))}
      </Section>
      <Section title="设备与更新" description="完成设定批数后进入候选验证。">
        <Form.Item name={["training", "device"]} label="训练设备">
          <Select
            disabled={locked}
            options={[
              {
                value: "cuda",
                label: "GPU（CUDA）",
                disabled: !options.devices.cuda,
              },
              { value: "cpu", label: "CPU", disabled: !options.devices.cpu },
            ]}
          />
        </Form.Item>
        <NumericFields
          path={["training"]}
          fields={trainingFields
            .slice(0, 3)
            .filter(([key]) => !locked || key === "updates")}
        />
        {!locked && (
          <Disclosure label="采样、优化器与评分窗口">
            <NumericFields
              path={["training"]}
              fields={trainingFields.slice(3)}
            />
          </Disclosure>
        )}
      </Section>
      {!locked && (
        <>
          <Section
            title="Transformer 结构"
            description="每一层独立配置，恢复默认值即可复现上轮的网络结构。"
          >
            <NumericFields
              path={["architecture"]}
              fields={[
                ["width", "模型宽度"],
                ["outputs", "混合输出数"],
              ]}
            />
            <Form.List name={["architecture", "layers"]}>
              {(layers, actions) => (
                <div className="alpha-lab-layers">
                  {layers.map((layer, index) => (
                    <div className="alpha-lab-layer" key={layer.key}>
                      <Space className="alpha-lab-layer-title">
                        <strong>第 {index + 1} 层</strong>
                        {layers.length > 1 && (
                          <Button
                            icon={<DeleteOutlined />}
                            aria-label={`删除第 ${index + 1} 层`}
                            type="text"
                            onClick={() => actions.remove(index)}
                          />
                        )}
                      </Space>
                      <NumericFields
                        path={[layer.name]}
                        fields={[
                          ["heads", "注意力头"],
                          ["neurons", "SwiGLU 中间宽度"],
                          ["loops", "复用次数"],
                          ["dropout", "Dropout", 0.05],
                        ]}
                      />
                    </div>
                  ))}
                  <Button
                    icon={<PlusOutlined />}
                    onClick={() =>
                      actions.add({
                        heads: 4,
                        neurons: 128,
                        loops: 3,
                        dropout: 0.1,
                      })
                    }
                  >
                    增加一层
                  </Button>
                </div>
              )}
            </Form.List>
          </Section>
          <Section
            title="联合奖励与候选入池"
            description="各奖励指标先在同一批候选内标准化，再按权重合成。权重填 0 可关闭对应指标。"
          >
            <NumericFields path={["reward", "weights"]} fields={rewardFields} />
            <NumericFields
              path={["reward"]}
              fields={[
                [
                  "complexity",
                  "复杂度惩罚",
                  0.01,
                  "从公式奖励扣除「系数 × 公式 token 数 ÷ 允许的最大 token 数」。系数越大，对长公式扣分越多。填 0 关闭。",
                ],
                [
                  "entropy",
                  "熵奖励",
                  0.01,
                  "更新模型时奖励更分散的公式 token 采样概率，减少过早集中到少数公式的趋势。系数越大，越鼓励探索。填 0 关闭。",
                ],
                [
                  "risk_free_rate",
                  "年化无风险利率",
                  0.01,
                  "计算夏普时，从按日均扣费收益换算的年收益中减去这一利率。按小数填写，例如 0.03 代表 3%。",
                ],
              ]}
            />
            <Form.Item
              label="日均换手率直接惩罚系数"
              name={["reward", "turnover_penalty"]}
              tooltip="从公式奖励直接扣除「系数 × 实际日均换手率」。例如系数 0.10、日均换手率 35% 时扣 0.035。填 0 关闭。"
              rules={[
                {
                  required: true,
                  type: "number",
                  min: 0,
                  message: "请输入非负的惩罚系数",
                },
              ]}
            >
              <InputNumber
                min={0}
                step={0.01}
                autoComplete="off"
                style={{ width: "100%", maxWidth: 288 }}
              />
            </Form.Item>
            <Disclosure label="各目标入池数量与过滤">
              <SelectionFields />
            </Disclosure>
            <Form.Item
              name="seed_formulas"
              label="导入种子公式"
              tooltip="支持加减乘除和数字常数，例如 close / lag(close, 5) - 1。导入公式与模型生成的公式一起在训练段选优。"
              extra="每行一条公式。"
            >
              <Input.TextArea
                autoComplete="off"
                rows={3}
                placeholder="rolling_mean(roe_ttm, 5)"
              />
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(previous, next) =>
                previous.seed_formulas !== next.seed_formulas ||
                previous.data?.fields !== next.data?.fields
              }
            >
              {(form) => (
                <AlphaSeedSources
                  fields={form.getFieldValue(["data", "fields"]) ?? []}
                  seeds={seedsFromText(
                    form.getFieldValue("seed_formulas") ?? "",
                  )}
                  apply={(items) =>
                    form.setFieldValue(
                      "seed_formulas",
                      [
                        ...seedsFromText(
                          form.getFieldValue("seed_formulas") ?? "",
                        ),
                        ...items,
                      ]
                        .map(seedLine)
                        .join("\n"),
                    )
                  }
                />
              )}
            </Form.Item>
          </Section>
          <Section title="训练与验证撮合">
            {snap && (
              <p>冻结基准 {snap.benchmark} · 收盘信号，下一交易日开盘执行</p>
            )}
            <BacktestFields />
          </Section>
        </>
      )}
    </>
  );
}
