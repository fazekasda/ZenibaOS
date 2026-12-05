# Pinned source closure of the Pimoroni Tufty 2350 v3.1.1 firmware.
#
# Every revision below is the exact commit that the vendor build at tag
# v3.1.1 checks out: the tag itself, the versions in its ci/micropython.sh,
# and the submodule gitlinks recorded at those commits. Keep the attribute
# names stable; default.nix places each source at the path the vendor CI uses.
{ fetchFromGitHub, fetchurl }:
let
  gh =
    owner: repo: rev: hash:
    fetchFromGitHub {
      inherit
        owner
        repo
        rev
        hash
        ;
    };
in
{
  "tufty2350" =
    gh "pimoroni" "tufty2350" "ee84772fb7f7d5424e9593029caba815c6f89c80"
      "sha256-4VgQnv7UDS8KbkPLvmKtnEMauZzZ7fbL4r6wNonLdxQ=";
  "micropython" =
    gh "pimoroni" "micropython" "41d1e007537f9b15cf13a9436228dd59d6485eca"
      "sha256-fYK5i4qW3asQUNclBj5qmtThvhayAL0XAlPIyv3ayQU=";
  "pico-sdk" =
    gh "raspberrypi" "pico-sdk" "98a542c1a62fb549ffb5d66a3e5892b06276b670"
      "sha256-QFKeOSYDuoSuVQsZ68fyQgVnGxZdBl8sehbQf665suM=";
  "cyw43-driver" =
    gh "georgerobotics" "cyw43-driver" "055d64274b014dd7b1c2fc94d26e8a18face7124"
      "sha256-oJcl5lbz75clyDKiH4gp2XMPGXuaef7W96gUZHaeap4=";
  "lwip" =
    gh "lwip-tcpip" "lwip" "77dcd25a72509eb83f72b033d219b1d40cd8eb95"
      "sha256-8TYbUgHNv9SV3l203WVfbwDEHFonDAQqdykiX9OoM34=";
  "mbedtls" =
    gh "Mbed-TLS" "mbedtls" "0bebf8b8c7f07abe3571ded48a11aa907a1ffb20"
      "sha256-qaNpmfqR53FuXvjODJR1NMZzSlc9cDWVzWF4amHQCeI=";
  "micropython-lib" =
    gh "micropython" "micropython-lib" "ee4bb8ff139e24c42b739935fbd8ec7c4d061e02"
      "sha256-nmGwxXwAO5DBTv+4A4l70Cdct21KVkjmjGZ5YntdulE=";
  "tinyusb" =
    gh "micropython" "tinyusb" "b549ac1d84cbbe550c9590951e2290098b3fb16c"
      "sha256-XUUZZBn5Jei1F7T5yo9SzhQboMGChzPlPtRFg5djiJw=";
  "btstack" =
    gh "bluekitchen" "btstack" "77e752abd6a0992334047a48038a5a3960e5c6bc"
      "sha256-tGRFJU3K+Ypv5RZoSsrqQwUTmz+GsqEekle3n/5h0HI=";
  "pimoroni-pico" =
    gh "pimoroni" "pimoroni-pico" "f5ad5244cff915d69cacd006fd3ccd71935b591e"
      "sha256-ytjMBI77IwK8yM7Dgq4NT3Op9VLIC/pqvhNUUzoCtLY=";
  "bme280" =
    gh "BoschSensortec" "BME280_driver" "c47f06eb44fc96970f0abfcc941ec16425b2a9e6"
      "sha256-RovjCcPh17r+i+eKvOjEpO01Y9oEK4TdUA6BL+nVwZE=";
  "bme68x" =
    gh "BoschSensortec" "BME68x-Sensor-API" "a31906a455fdde92e3ce5aeaa946ee4a20af5697"
      "sha256-kHj2tsP5IYyKgrwFZqUiqjQ4Gp4sUnNi0o3oscFt014=";
  "bme69x" =
    gh "boschsensortec" "BME690_SensorAPI" "4381e37a6dceacf0dcb79df2143793062f8eab56"
      "sha256-ElT/AYgoE7oPWX2gzy5EY9sg/Rg0r4wXSeHPRV63wf0=";
  "bmp280" =
    gh "pimoroni" "BMP280_driver" "2b5273fe8f8ba3682c7651082f0503079472fe72"
      "sha256-FhPZJE7IRflYHPGeFHaya/1QJBvFlME1lQPhpY7It/I=";
  "mlx90640" =
    gh "melexis" "mlx90640-library" "4dbbc56957b6cb7fce2f7ba2d6351c3f5446f0cb"
      "sha256-Ju62XPinqgNYQk8EKrqHyW0lnuIRO5NrhYpz+EPAA9M=";
  "scd4x" =
    gh "Sensirion" "embedded-i2c-scd4x" "d953712213957544b5429542381fd7629cbb3786"
      "sha256-IhqFo6H9AugFKmUiKPIvP0+5nop1vVQ+Olx5tP73okQ=";
  "vl53l5cx" =
    gh "ST-mirror" "VL53L5CX_ULD_driver" "80de451b3c50ef998e8a4a745e9fe8ef29314650"
      "sha256-twazoJ8tCpzd1xSZiiHwihAjsoKB1VOyyA5qDbsdK1E=";
  "qrcode" =
    gh "pimoroni" "QR-Code-Generator" "1a7c2d67a8cf24848b92acb6379328ad6842ab77"
      "sha256-aUQ0KCGQ5lZMIstWoSsrk96JprzoC/vdc6DcNUgTL50=";
  "ulab" =
    gh "v923z" "micropython-ulab" "20f7259a471fe180ad64279a6970eb991537cffb"
      "sha256-ulAqvFd3PvQFiwnarmp1X6yYyyxiozARp4AFilx1n8o=";
  "picovector-micropython" =
    gh "pimoroni" "picovector-micropython" "1338077eaaab2ca60bc91653f79f48996b34e469"
      "sha256-UnUavJj6aI/1Lnvyu9a1zvVE8mIuzW/QvEcx6XKwiho=";
  "picovector" =
    gh "pimoroni" "picovector" "5aad22c0441651f8f769a5ccd104fd0112b04cd6"
      "sha256-C9WP/2kxCYnirIhjifLalrqgm8OlYcLTfRqtrNdtzNg=";
  "py_decl" =
    gh "gadgetoid" "py_decl" "a245d5fca3877c79357198a600db8c3c5b5ad245"
      "sha256-ZwssBKutGYsvLX8PbVtQbfXMopU+Bl2Xcd8zRqWjIHE=";
  "dir2uf2" =
    gh "gadgetoid" "dir2uf2" "761d95a51e956b9af0fbc54b9fc8e7cae6b41123"
      "sha256-MnZztt3m7eiBxjG1Lu7Ruecn3m1Rm/hvTkcPU5yGBsE=";
  "ffsmake" =
    gh "gadgetoid" "ffsmake" "53d7dc49b8e36cfd7e9ba9827a9e0b684df5075c"
      "sha256-1Y9OrI26novSV9SPxthv+K5VRLN78vGBCrRnziC9H0E=";
  "oofatfs" =
    gh "micropython" "oofatfs" "83b75167a40425ba21592b2203b99b7d7d51d979"
      "sha256-0n6eNzYp1G/Us+r6KwcCOVXIlMY86Ha4GDO0GNiK5K4=";
  "picotool" =
    gh "raspberrypi" "picotool" "6f6458d792b93685a11423b244a585eaa99eafcf"
      "sha256-w9kVCdwevEjc12NNZWztehp6SSgsd9ehSaxqc9sg4O4=";

  # ci/requirements.txt: littlefs-python==0.12.0, imported by dir2uf2.
  littlefs-python = fetchurl {
    url = "https://files.pythonhosted.org/packages/6d/60/f50fa1d706bcb5fb47c888b400a4ce345bad3f0ae26b42edf0de0baf0475/littlefs_python-0.12.0.tar.gz";
    hash = "sha256-pd6oXhQVyIkEbvmUxbh1m/2XxGV0OFxWCQB0esRgql8=";
  };

  # Published vendor images, used only to compare against the local build.
  release-uf2 = fetchurl {
    url = "https://github.com/pimoroni/tufty2350/releases/download/v3.1.1/tufty-v3.1.1-micropython.uf2";
    hash = "sha256-QgI3RWmAyEgV40wbRkNQXNSqra5xUMx9XtQSw3u/RSY=";
  };
}
