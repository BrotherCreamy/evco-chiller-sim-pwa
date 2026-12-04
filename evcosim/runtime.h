/* Stand-in for the EVCO C-Pro 3 runtime that UNI-PRO algorithms are compiled
 * against (Def_Type.h / Drivers.h on the real toolchain). Only what the
 * project's algorithms use is provided. Values marked ASSUMED were not taken
 * from EVCO headers. */
#include <stdint.h>
#include <string.h>

typedef uint8_t  CJ_BIT;
typedef uint8_t  CJ_BYTE;
typedef int8_t   CJ_S_BYTE;
typedef uint8_t  CJ_LED;
typedef uint16_t CJ_WORD;
typedef int16_t  CJ_SHORT;
typedef uint32_t CJ_DWORD;
typedef int32_t  CJ_LONG;
typedef uint32_t CJ_IP_ADDRESS;
typedef struct { CJ_SHORT Value; CJ_BYTE Error; } CJ_ANALOG;

/* ASSUMED: analogue readings outside these limits mean "probe fault". */
#ifndef CJ_AI_MIN_RESERVED
#define CJ_AI_MIN_RESERVED (-32000)
#endif
#ifndef CJ_AI_MAX_RESERVED
#define CJ_AI_MAX_RESERVED (32000)
#endif

typedef struct {
    uint32_t cycle_ms;        /* duration of one main cycle, set by the host */
    uint8_t  sec_tic;         /* 1 for the one cycle in which a second elapses */
    uint8_t  min_tic;         /* 1 for the one cycle in which a minute elapses */
    uint8_t  first_main;      /* 1 during the first cycle after power-up */
    uint32_t overflow_errors;
    uint32_t divzero_errors;
    int32_t  lcd_backlight;
    int32_t  modbus_address, modbus_baud, modbus_parity, modbus_stopbit;
    uint32_t ip_address, subnet_mask, gateway;
} sim_sys_t;

sim_sys_t sim_sys;

#define CJ_GetSecondTic()            (sim_sys.sec_tic)
#define CJ_GetMinuteTic()            (sim_sys.min_tic)
#define CJ_IsFirstMain()             (sim_sys.first_main)
#define CJ_Overflow_Error_Write()    (sim_sys.overflow_errors++)
#define CJ_DivByZero_Error_Write()   (sim_sys.divzero_errors++)
#define CJ_LCDBackLightWrite(v)      (sim_sys.lcd_backlight = (int32_t)(v))
#define CJ_ModbusAddressWrite(v)     (sim_sys.modbus_address = (int32_t)(v))
#define CJ_ModbusBaudWrite(v)        (sim_sys.modbus_baud = (int32_t)(v))
#define CJ_ModbusParityWrite(v)      (sim_sys.modbus_parity = (int32_t)(v))
#define CJ_ModbusStopBitWrite(v)     (sim_sys.modbus_stopbit = (int32_t)(v))
#define CJ_TCPIP_Address_Write(v)    (sim_sys.ip_address = (uint32_t)(v))
#define CJ_TCPIP_SubnetMask_Write(v) (sim_sys.subnet_mask = (uint32_t)(v))
#define CJ_TCPIP_Gateway_Write(v)    (sim_sys.gateway = (uint32_t)(v))

/* Timer entities. ASSUMED semantics (the Timer block has no C source in the
 * project): unit is seconds; an up timer counts while 'enable' is 1, restarts
 * on a rising edge of 'reset' and is zeroed while 'clear' is 1; a down timer
 * is loaded while 'reset' is 1, zeroed while 'clear' is 1 and otherwise counts
 * down to 0. */
typedef struct { CJ_WORD val; uint32_t acc_ms; CJ_BIT prev_reset; } sim_timer_t;

static CJ_WORD sim_timer_up(sim_timer_t *t, CJ_BIT enable, CJ_BIT reset, CJ_BIT clear, CJ_WORD max)
{
    if (clear) { t->val = 0; t->acc_ms = 0; }
    else {
        if (reset && !t->prev_reset) { t->val = 0; t->acc_ms = 0; }
        if (enable) {
            t->acc_ms += sim_sys.cycle_ms;
            while (t->acc_ms >= 1000) { t->acc_ms -= 1000; if (t->val < max) t->val++; }
        }
    }
    t->prev_reset = reset;
    return t->val;
}

static CJ_WORD sim_timer_down(sim_timer_t *t, CJ_BIT reset, CJ_WORD reload, CJ_BIT clear, CJ_WORD max)
{
    if (clear) { t->val = 0; t->acc_ms = 0; }
    else if (reset) { t->val = reload > max ? max : reload; t->acc_ms = 0; }
    else if (t->val > 0) {
        t->acc_ms += sim_sys.cycle_ms;
        while (t->acc_ms >= 1000) { t->acc_ms -= 1000; if (t->val > 0) t->val--; }
    }
    return t->val;
}
