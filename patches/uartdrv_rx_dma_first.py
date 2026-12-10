"""Patch UARTDRV so a completed receive starts the next DMA before its callback.

In ReceiveDmaComplete() (platform/emdrv/uartdrv/src/uartdrv.c, Simplicity SDK
2024.6.3) the completed buffer's callback runs first, and only then the DMA starts on
the next queued buffer. Meanwhile only the USART's own buffer (about 3 bytes) holds
incoming bytes; with no flow control, bytes are lost if the interrupt is late or the
callback slow. This keeps the completed buffer's fields, dequeues it, starts the next
DMA, and only then runs the callback. A callback that queues a new receive (as
OpenThread's does) then finds the DMA already running, as before.

Usage: python3 uartdrv_rx_dma_first.py <path to uartdrv.c>
Fails if the original block is not found exactly once.
"""

import sys

OLD = """  CORE_ENTER_ATOMIC();

  if (buffer->callback != NULL) {
    buffer->callback(handle, buffer->transferStatus, buffer->data, buffer->transferCount - buffer->itemsRemaining);
  }
  // Dequeue the current tail Rx operation, check if more in queue
  DequeueBuffer(handle->rxQueue, &buffer);

  if (handle->rxQueue->used > 0) {
    GetTailBuffer(handle->rxQueue, &buffer);
    StartReceiveDma(handle, buffer);
  } else {
#if EMDRV_UARTDRV_FLOW_CONTROL_ENABLE
    handle->fcSelfState = uartdrvFlowControlOff;
    FcApplyState(handle);
#endif
    handle->rxDmaActive = false;

    if (handle->fcType != uartdrvFlowControlHwUart) {
      DisableReceiver(handle);
    }
  }
  CORE_EXIT_ATOMIC();
  return true;
}
"""

NEW = """  CORE_ENTER_ATOMIC();

  // Patched: keep the completed buffer's fields, start the next receive DMA, and
  // only then run the callback, so incoming bytes do not wait in the USART's own
  // few bytes of buffer while it runs (the queue slot may be reused by then).
  UARTDRV_Callback_t doneCallback = buffer->callback;
  Ecode_t doneStatus = buffer->transferStatus;
  uint8_t *doneData = buffer->data;
  UARTDRV_Count_t doneCount = buffer->transferCount - buffer->itemsRemaining;

  // Dequeue the current tail Rx operation, check if more in queue
  DequeueBuffer(handle->rxQueue, &buffer);

  if (handle->rxQueue->used > 0) {
    GetTailBuffer(handle->rxQueue, &buffer);
    StartReceiveDma(handle, buffer);
  } else {
#if EMDRV_UARTDRV_FLOW_CONTROL_ENABLE
    handle->fcSelfState = uartdrvFlowControlOff;
    FcApplyState(handle);
#endif
    handle->rxDmaActive = false;

    if (handle->fcType != uartdrvFlowControlHwUart) {
      DisableReceiver(handle);
    }
  }

  if (doneCallback != NULL) {
    doneCallback(handle, doneStatus, doneData, doneCount);
  }
  CORE_EXIT_ATOMIC();
  return true;
}
"""

path = sys.argv[1]
with open(path, "rb") as f:
    text = f.read().decode("utf-8")
count = text.count(OLD)
if count != 1:
    sys.exit(f"{path}: expected the original block once, found it {count} times")
with open(path, "wb") as f:
    f.write(text.replace(OLD, NEW).encode("utf-8"))
print(f"{path}: receive DMA now restarts before the callback")
