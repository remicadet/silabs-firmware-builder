"""Add receive-loss counters to OpenThread's EFR32 UART layer (diagnostic build).

Patches protocol/openthread/platform-abstraction/efr32/uartdrv_uart.c (Simplicity SDK
2024.6.3, after the 1024-byte buffer patch or without it). Every 10 s the RCP writes
one line to the Spinel debug stream (the host logs it as "RCP => uartdbg ..."):

  isr     USART RX interrupts (one per received byte the CPU saw first, or late)
  stolen  of those, the receive buffer held a byte when the handler read it to clear
          the interrupt (USART_STATUS_RXDATAV): a byte the DMA may never get
  nouf    the handler's read did not underflow (USART_IF_RXUF stayed clear): the
          read returned a real byte, second view of "stolen"
  rxof    USART receive overflow flag seen (a byte lost in hardware: the DMA was late)
  err     receive completions with a status other than OK (frame or parity error)
  full    completed buffers dropped because the ring looked full (exact check)
  ovr     copies into the ring larger than its free room (unread bytes overwritten)
  dma     receive DMA completions; bytes: bytes they carried

Usage: python3 uart_counters.py <path to uartdrv_uart.c>
Fails if any block it changes is not found exactly once.
"""

import sys

EDITS = [
    (
        '#include "utils/uart.h"\n',
        '#include "utils/uart.h"\n'
        "#include <stdio.h>\n"
        "#include <openthread/ncp.h>\n"
        "#include <openthread/platform/alarm-milli.h>\n",
    ),
    (
        "static ReceiveFifo_t sReceiveFifo;\n",
        """static ReceiveFifo_t sReceiveFifo;

// Patched (diagnostic counters, see uart_counters.py in the firmware builder).
static volatile uint32_t sDbgIsr, sDbgStolen, sDbgNoUnderflow, sDbgRxof, sDbgStatusErr;
static volatile uint32_t sDbgRingFull, sDbgRingOverrun, sDbgDmaDone, sDbgBytes;
static uint32_t          sDbgLastReport;

static void dbgCheckRoom(uint32_t aLength)
{
    uint32_t used = (sReceiveFifo.mTail + kReceiveFifoSize - sReceiveFifo.mHead) % kReceiveFifoSize;
    if (aLength > kReceiveFifoSize - 1 - used)
    {
        sDbgRingOverrun++;
    }
}
""",
    ),
    (
        "    sRxDataReady = true;\n    CLEAR_RX_IRQ();\n",
        """    sRxDataReady = true;
#ifdef SL_CATALOG_UARTDRV_USART_PRESENT
    sDbgIsr++;
    if (USART_StatusGet(UART_PERIPHERAL) & USART_STATUS_RXDATAV)
    {
        sDbgStolen++;
    }
    USART_IntClear(UART_PERIPHERAL, USART_IF_RXUF);
    CLEAR_RX_IRQ();
    if (!(USART_IntGet(UART_PERIPHERAL) & USART_IF_RXUF))
    {
        sDbgNoUnderflow++;
    }
#else
    CLEAR_RX_IRQ();
#endif
""",
    ),
    (
        """    OT_UNUSED_VARIABLE(aStatus);

    // We can only write if incrementing mTail doesn't equal mHead
    if (sReceiveFifo.mHead != (sReceiveFifo.mTail + aCount - lastCount) % kReceiveFifoSize)
    {
        memcpy(sReceiveFifo.mBuffer + sReceiveFifo.mTail, aData + lastCount, aCount - lastCount);
        sReceiveFifo.mTail = (sReceiveFifo.mTail + aCount - lastCount) % kReceiveFifoSize;
        lastCount          = 0;
    }
""",
        """    OT_UNUSED_VARIABLE(aStatus);

    sDbgDmaDone++;
    sDbgBytes += aCount;
    if (aStatus != ECODE_EMDRV_UARTDRV_OK)
    {
        sDbgStatusErr++;
    }
    dbgCheckRoom(aCount - lastCount);

    // We can only write if incrementing mTail doesn't equal mHead
    if (sReceiveFifo.mHead != (sReceiveFifo.mTail + aCount - lastCount) % kReceiveFifoSize)
    {
        memcpy(sReceiveFifo.mBuffer + sReceiveFifo.mTail, aData + lastCount, aCount - lastCount);
        sReceiveFifo.mTail = (sReceiveFifo.mTail + aCount - lastCount) % kReceiveFifoSize;
        lastCount          = 0;
    }
    else
    {
        sDbgRingFull++;
    }
""",
    ),
    (
        """    if (aCount > lastCount)
    {
        memcpy(""",
        """    if (aCount > lastCount)
    {
        dbgCheckRoom(aCount - lastCount);
        memcpy(""",
    ),
    (
        """void efr32UartProcess(void)
{
    processReceive();
    processTransmit();
}
""",
        """static void dbgReport(void)
{
    uint32_t now = otPlatAlarmMilliGetNow();
    char     line[200];
    int      length;

#ifdef SL_CATALOG_UARTDRV_USART_PRESENT
    if (USART_IntGet(UART_PERIPHERAL) & USART_IF_RXOF)
    {
        USART_IntClear(UART_PERIPHERAL, USART_IF_RXOF);
        sDbgRxof++;
    }
#endif
    if (now - sDbgLastReport < 10000)
    {
        return;
    }
    sDbgLastReport = now;
    length         = snprintf(line, sizeof(line),
                              "uartdbg ms=%lu isr=%lu stolen=%lu nouf=%lu rxof=%lu err=%lu full=%lu ovr=%lu "
                                      "dma=%lu bytes=%lu\\n",
                              (unsigned long)now, (unsigned long)sDbgIsr, (unsigned long)sDbgStolen,
                              (unsigned long)sDbgNoUnderflow, (unsigned long)sDbgRxof,
                              (unsigned long)sDbgStatusErr, (unsigned long)sDbgRingFull,
                              (unsigned long)sDbgRingOverrun, (unsigned long)sDbgDmaDone,
                              (unsigned long)sDbgBytes);
    if (length > 0)
    {
        if (length >= (int)sizeof(line))
        {
            length = (int)sizeof(line) - 1;
        }
        (void)otNcpStreamWrite(0, (const uint8_t *)line, length);
    }
}

void efr32UartProcess(void)
{
    processReceive();
    processTransmit();
    dbgReport();
}
""",
    ),
]

path = sys.argv[1]
with open(path, "rb") as f:
    text = f.read().decode("utf-8")
for old, new in EDITS:
    count = text.count(old)
    if count != 1:
        sys.exit(f"{path}: expected this block once, found it {count} times:\n{old}")
    text = text.replace(old, new)
with open(path, "wb") as f:
    f.write(text.encode("utf-8"))
print(f"{path}: receive-loss counters added")
