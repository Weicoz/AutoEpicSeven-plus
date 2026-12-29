import {EventEmitter} from 'node:events';
import {shallowMount} from '@vue/test-utils';
import {nextTick} from 'vue';
import {expect, test, vi} from 'vitest';
import Launch from '/@/views/Launch.vue';
import {ALAS_FAILED, ALAS_LOG, ALAS_READY, INSTALLER_READY} from '@common/constant/eventNames';

const ipc = new EventEmitter();
vi.mock('@ant-design/icons-vue', () => ({LoadingOutlined: {name: 'LoadingOutlined'}}));
vi.mock('/@/store/modules/app', () => ({useAppStoreWithOut: () => ({webuiUrl: 'about:blank'})}));
vi.mock('/@/hooks/useIpcRenderer', () => ({default: () => ({
  ipcRendererOn: ipc.on.bind(ipc), ipcRendererSend: vi.fn(),
})}));
vi.mock('/@/hooks/useI18n', () => ({useI18n: () => ({t: (key: string) => key})}));

for (const outcome of ['page-ready', 'login-required', 'failure']) {
  test(`startup waits for ${outcome} after the listener opens`, async () => {
    const view = shallowMount(Launch);
    try {
      ipc.emit(ALAS_LOG, null, 'Process: [ 100% ]');
      await nextTick();
      const progress = () => view.getComponent({name: 'ProgressBar'}).props('progressValue');
      expect(view.get('[role=status]').text()).toBe('launch.update');
      expect(view.text()).not.toContain('100%');
      expect(progress()).toBeLessThan(100);
      ipc.emit(INSTALLER_READY);
      await nextTick();
      expect(view.get('[role=status]').text()).toBe('launch.service');
      const serviceProgress = progress();
      expect(view.findComponent({name: 'Alas'}).exists()).toBe(false);
      ipc.emit(ALAS_READY);
      await nextTick();
      const frame = view.getComponent({name: 'Alas'});
      expect(view.get('[role=status]').text()).toBe('launch.page');
      expect(progress()).toBeGreaterThan(serviceProgress);
      expect(progress()).toBeLessThan(100);
      expect((frame.element as HTMLElement).style.display).toBe('none');
      if (outcome === 'failure') {
        ipc.emit(ALAS_FAILED, null, 'Service stopped');
        await nextTick();
        expect(view.get('[role=status]').text()).toBe('Service stopped');
        expect(view.findComponent({name: 'Alas'}).exists()).toBe(false);
      } else {
        frame.vm.$emit(outcome);
        await nextTick();
        expect(view.find('[role=status]').exists()).toBe(false);
        expect((frame.element as HTMLElement).style.display).not.toBe('none');
      }
    } finally {
      view.unmount();
      ipc.removeAllListeners();
    }
  });
}
