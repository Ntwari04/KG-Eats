import 'package:flutter/material.dart';

import '../app/theme.dart';

/// The Kigali Eats mark: a lime tile with an ink fork and knife, and the name beside it.
class BrandMark extends StatelessWidget {
  const BrandMark({super.key, this.label = 'Kigali Eats Courier'});

  final String label;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Container(
          width: 40,
          height: 40,
          decoration: BoxDecoration(color: KeColors.lime, borderRadius: BorderRadius.circular(KeRadius.md)),
          child: const Icon(Icons.restaurant, color: KeColors.ink, size: 22),
        ),
        const SizedBox(width: KeSpace.md),
        Flexible(
          child: Text(label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
        ),
      ],
    );
  }
}
