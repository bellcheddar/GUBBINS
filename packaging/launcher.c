/* GUBBINS.app's only program: runs Resources/launch.sh, which opens GUBBINS in Terminal.
   It is compiled rather than a script so the app can be signed and notarised cleanly. */
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    char raw[PATH_MAX], exe[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) != 0 || realpath(raw, exe) == NULL) return 1;
    if (snprintf(script, sizeof script, "%s/../Resources/launch.sh", dirname(exe)) >= (int)sizeof script) return 1;
    execl("/bin/bash", "bash", script, (char *)NULL);
    perror("GUBBINS");
    return 1;
}
