import { test, expect } from '@playwright/test';

for (const width of [800, 1280, 1920]) {
  test(`CIDR descriptions retain readable width at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto('/?panel=tun');
    for (const name of ['TUN 接管网段']) {
      const editor = page.getByRole('textbox', { name });
      const label = editor.locator('..').locator('.config-row-label');
      const a = await label.boundingBox();
      const b = await editor.boundingBox();
      expect(a).not.toBeNull(); expect(b).not.toBeNull();
      expect(a!.width).toBeGreaterThan(240);
      expect(b!.y).toBeGreaterThanOrEqual(a!.y + a!.height);
      expect(Math.abs(a!.width - b!.width)).toBeLessThan(2);
    }
  });
}

test.beforeEach(async ({ page }) => {
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname === '127.0.0.1') return route.continue();
    throw new Error(`Unexpected external request: ${route.request().url()}`);
  });
});

test('running TUN settings can be edited and applied without manual toggling', async ({ page }) => {
  await page.goto('/?panel=tun&hold-apply=1');
  const cidrs = page.getByRole('textbox', { name: 'TUN 接管网段' });
  await expect(cidrs).toBeEnabled();
  await expect(page.getByText('保存后会自动重建 TUN', { exact: false })).toBeVisible();
  await cidrs.fill('16.0.0.0/8\n203.0.113.10/32');
  await page.getByRole('button', { name: '保存并应用' }).click();
  await expect(page.getByRole('button', { name: '应用中...', exact: true })).toBeDisabled();
  await expect(cidrs).toBeDisabled();
  await expect(page.getByLabel('保存结果')).toBeEmpty();
  await page.evaluate(() => window.dispatchEvent(new Event('fixture-finish-tun-apply')));
  await expect(page.getByRole('button', { name: '已应用', exact: true })).toBeEnabled();
  await expect(page.getByLabel('保存结果')).toContainText('"includeCidrs":["16.0.0.0/8","203.0.113.10/32"]');
  await expect(cidrs).toBeEnabled();
});

test('apply failure remains visible and does not report saved', async ({ page }) => {
  await page.goto('/?panel=tun&mode=failure');
  const cidrs = page.getByRole('textbox', { name: 'TUN 接管网段' });
  await cidrs.fill('203.0.113.10/32');
  await page.getByRole('button', { name: '保存并应用' }).click();
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('内核拒绝应用配置');
  await expect(alert).toContainText('已恢复原保存配置与运行状态：路由安装失败');
  await expect(page.getByRole('button', { name: /^(已应用|已保存，启动后生效)$/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '保存并应用' })).toBeEnabled();
  await expect(cidrs).toHaveValue('203.0.113.10/32');
  await expect(page.getByLabel('保存结果')).toBeEmpty();
});

test('client TUN settings stay authoritative with a legacy profile observation', async ({ page }) => {
  await page.goto('/?panel=tun&mode=profile');
  await expect(page.getByText('下方内容仅作为 ZNet-Sink 缺省值', { exact: false })).toHaveCount(0);
  await expect(page.getByRole('textbox', { name: 'TUN 接管网段' })).toBeEnabled();
  await expect(page.getByText('保存后会自动重建 TUN', { exact: false })).toBeVisible();
});

test('TUN exposes one link to the shared bypass policy instead of a second editor', async ({page}) => {
  await page.goto('/?panel=tun');
  await expect(page.getByRole('textbox', {name:'TUN 排除网段'})).toHaveCount(0);
  await expect(page.getByRole('button', {name:'管理绕过规则'})).toBeVisible();
});
