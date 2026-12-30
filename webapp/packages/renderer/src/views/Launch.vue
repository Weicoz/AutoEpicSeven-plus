<template>
  <div class="w-full h-full relative">
    <Alas
      v-if="stage === 'page' && !failure"
      v-show="showPage"
      @page-ready="showPage = true"
      @login-required="showPage = true"
      @failed="failure = t('launch.failed')"
    />
    <section
      v-if="!showPage || failure"
      class="w-full h-full flex justify-center items-center flex-col"
    >
      <LoadingOutlined v-if="!failure" class="text-6xl text-primary mb-10" />
      <AlasTitle />
      <div class="mt-5 text-xl" role="status">
        {{ failure || t(`launch.${stage}`) }}
      </div>
      <div
        id="scrollRef"
        ref="scrollRef"
        class="w-10/12 max-w-156 h-96 mt-5 overflow-y-scroll overscroll-contain"
      >
        <pre
          v-for="(logInfo, index) in logInfos"
          :key="index"
          class="text-xs text-gray-400 w-full max-w-full whitespace-pre-wrap break-all"
        >{{ logInfo }}</pre>
      </div>
      <ProgressBar class="absolute inset-x-0 bottom-0" :progress-value="progress" />
    </section>
  </div>
</template>

<script lang="ts" setup>
import {computed, nextTick, onMounted, ref} from 'vue';
import Alas from '/@/components/Alas.vue';
import AlasTitle from '/@/components/AlasTitle.vue';
import ProgressBar from '/@/components/ProgressBar.vue';
import useIpcRenderer from '/@/hooks/useIpcRenderer';
import {useI18n} from '/@/hooks/useI18n';
import {LoadingOutlined} from '@ant-design/icons-vue';
import {ALAS_FAILED, ALAS_LOG, ALAS_READY, INSTALLER_READY, WINDOW_READY} from '@common/constant/eventNames';

const {t} = useI18n();
const {ipcRendererOn, ipcRendererSend} = useIpcRenderer();
const logInfos = ref<string[]>([]);
const scrollRef = ref<HTMLElement>();
const stage = ref<'update' | 'service' | 'page'>('update');
const showPage = ref(false);
const failure = ref('');
const updateProgress = ref(0);
// Each phase owns one third. The home page itself replaces the final progress bar.
const progress = computed(() => {
  if (stage.value === 'page') return 67;
  if (stage.value === 'service') return 33;
  return Math.floor(updateProgress.value / 3);
});

onMounted(() => {
  ipcRendererOn(INSTALLER_READY, () => { stage.value = 'service'; });
  ipcRendererOn(ALAS_READY, () => { stage.value = 'page'; });
  ipcRendererOn(ALAS_FAILED, (_, message: string) => { failure.value = message; });
  ipcRendererOn(ALAS_LOG, async (_, message: string) => {
    const marker = message.trim().match(/^Process: \[\s*(\d+)%\s*\]$/);
    if (marker) {
      const value = Number(marker[1]);
      if (value < 100 && stage.value === 'update') updateProgress.value = value;
      return;
    }
    logInfos.value.push(message);
    await nextTick();
    scrollRef.value?.scrollTo(0, scrollRef.value.scrollHeight);
  });
  ipcRendererSend(WINDOW_READY, true);
});
</script>

<style lang="less" scoped>
  #scrollRef::-webkit-scrollbar {
    width: 3px;
    height: 1px;
  }

  #scrollRef::-webkit-scrollbar-thumb {
    border-radius: 10px;
    background: #aeaeae;
  }

  #scrollRef::-webkit-scrollbar-track {
    border-radius: 10px;
    background: #ededed;
  }
</style>
